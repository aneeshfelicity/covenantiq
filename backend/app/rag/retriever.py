"""Desk-scoped hybrid retriever: Qdrant dense (desk pre-filter) + BM25 over the identically pre-filtered corpus,
RRF (k=60) fusion, cross-encoder rerank (lexical fallback). Naive mode = dense top-k only (still RLS-filtered).
VECTOR_BACKEND=databricks swaps the dense leg for Mosaic AI Vector Search (same desk pre-filter); BM25, RRF and rerank
stay in-process. Chunks come from the lakehouse layer, so LAKEHOUSE_BACKEND=databricks reads them from Unity Catalog."""
from __future__ import annotations

import json
import logging
import math
import os
import pickle
import re
import threading
import time
import uuid
from typing import Any

import numpy as np

from backend.app.config import settings
from backend.app.rag.schemas import Hit

log = logging.getLogger("covenantiq.retriever")
_TOK = re.compile(r"[a-z0-9]+(?:\.[0-9]+)*")
_STOP = set(["the", "a", "an", "of", "to", "and", "or", "in", "on", "for", "is", "are", "be", "by", "with", "as", "at", "this", "that", "what", "which", "how", "does", "do", "our", "we", "it", "its", "from", "under", "per", "any", "all", "can", "i", "me", "my", "show", "tell", "please", "about"])
RRF_K = 60
CANDIDATES = 15
RERANK_TOP_N = 10

# Small, auditable domain-synonym map: analysts say "footnotes", filings say "Notes to Financial Summary".
_SYNONYMS = {
    r"\bfoot ?notes?\b": "notes to financial summary footnote",
    r"\bapprovals?\b": "approval consent waiver",
    r"\bkyc\b": "know your customer due diligence",
    r"\bedd\b": "enhanced due diligence",
    r"\bcure\b": "equity cure",
}


def expand_query(query: str) -> str:
    extra = [v for k, v in _SYNONYMS.items() if re.search(k, query, re.I)]
    return f"{query} {' '.join(extra)}" if extra else query
RERANK_MAX_CHARS = 700


def tokenize(text: str) -> list[str]:
    return [t for t in _TOK.findall((text or "").lower()) if t not in _STOP]


def _snippet(text: str, n: int = 280) -> str:
    t = re.sub(r"<!--.*?-->", "", text or "", flags=re.DOTALL)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:n] + ("…" if len(t) > n else "")


class Retriever:
    _instance: Retriever | None = None
    _lock = threading.Lock()

    @classmethod
    def get(cls) -> Retriever:
        with cls._lock:
            if cls._instance is None:
                cls._instance = Retriever()
            return cls._instance

    def __init__(self) -> None:
        self.chunks: dict[str, dict] = {}
        self.order: list[str] = []
        self.client = None
        self.qdrant_mode = "none"
        self.embedder = None
        self.reranker = None
        self.reranker_name = "lexical-overlap"
        self._bm25_cache: dict[tuple, tuple] = {}
        self._tokens: dict[str, list[str]] = {}
        self._rlock = threading.RLock()
        self.last_dense_error: str | None = None
        self.load()

    @staticmethod
    def _vs_databricks() -> bool:
        return settings.vector_backend == "databricks"

    # ------------------------------------------------------------------ loading
    def load(self) -> None:
        with self._rlock:
            self._load_chunks()
            self._load_embedder()
            self._load_bm25_tokens()
            self._load_qdrant()
            self._bm25_cache.clear()

    def reload(self) -> None:
        self.load()

    def _load_chunks(self) -> None:
        from backend.app.tools import lakehouse_sql as lh

        rows = lh.read_rows("silver", "silver_document_chunks")
        self.chunks = {r["chunk_id"]: r for r in rows}
        self.order = [r["chunk_id"] for r in rows]

    def _load_embedder(self) -> None:
        if self._vs_databricks():
            return  # query embeddings are computed by the Databricks-managed embedding endpoint
        if self.embedder is None:
            from pipelines.embeddings import get_embedder

            self.embedder = get_embedder()

    @property
    def embedding_backend(self) -> str:
        if self._vs_databricks():
            return f"databricks:{settings.databricks_embedding_endpoint}"
        return getattr(self.embedder, "name", "unknown")

    def _load_bm25_tokens(self) -> None:
        self._tokens = {}
        try:
            with open(settings.bm25_path, "rb") as f:
                obj = pickle.load(f)
            if isinstance(obj, dict):
                ids = obj.get("chunk_ids") or obj.get("ids")
                toks = obj.get("corpus") or obj.get("tokenized_corpus") or obj.get("tokens")
                if ids and toks and len(ids) == len(toks):
                    self._tokens = {i: tokenize(self.chunks[i].get("section_path", "")) + list(t)
                                    for i, t in zip(ids, toks) if i in self.chunks}
        except Exception as e:
            log.info("bm25.pkl not reused (%s); tokenizing silver chunks", e)
        for cid, r in self.chunks.items():
            if cid not in self._tokens:
                self._tokens[cid] = tokenize(f"{r.get('section_path', '')} {r.get('text', '')}")

    def _load_qdrant(self) -> None:
        from qdrant_client import QdrantClient

        if self.client is not None and self.qdrant_mode == "disk":
            try:  # re-open on reload to see new points
                self.client.close()
            except Exception:
                pass
        self.client = None
        if self._vs_databricks():
            self.qdrant_mode = "databricks-vector-search"
            return
        try:
            if os.environ.get("QDRANT_FORCE_MEMORY") == "1":
                raise RuntimeError("forced memory")
            c = QdrantClient(path=str(settings.qdrant_path))
            cnt = c.count(settings.qdrant_collection, exact=True).count
            if cnt != len(self.chunks):
                c.close()
                raise RuntimeError(f"on-disk collection out of sync ({cnt} points vs {len(self.chunks)} chunks)")
            self.client, self.qdrant_mode = c, "disk"
            return
        except Exception as e:
            log.warning("Qdrant on-disk unavailable (%s); rebuilding in-memory collection", str(e)[:160])
        self._build_memory_qdrant()

    def _build_memory_qdrant(self) -> None:
        from qdrant_client import QdrantClient, models

        c = QdrantClient(":memory:")
        vecs = None
        try:
            arr = np.load(settings.embeddings_path)
            ids = json.loads(settings.embedding_ids_path.read_text())
            m = {i: arr[k] for k, i in enumerate(ids)}
            if all(cid in m for cid in self.order) and arr.shape[1] == getattr(self.embedder, "dim", arr.shape[1]):
                vecs = np.stack([m[cid] for cid in self.order])
        except Exception:
            vecs = None
        if vecs is None:
            vecs = self.embedder.embed([self.chunks[cid].get("text", "") for cid in self.order])
        c.create_collection(settings.qdrant_collection,
                            vectors_config=models.VectorParams(size=int(vecs.shape[1]), distance=models.Distance.COSINE))
        pts = [models.PointStruct(id=str(uuid.uuid5(uuid.NAMESPACE_URL, cid)), vector=vecs[k].tolist(),
                                  payload={kk: (vv if isinstance(vv, (str, int, float, bool, type(None))) else str(vv))
                                           for kk, vv in self.chunks[cid].items()})
               for k, cid in enumerate(self.order)]
        if pts:
            c.upsert(settings.qdrant_collection, points=pts)
        self.client, self.qdrant_mode = c, "memory"

    def _load_reranker(self) -> None:
        if self.reranker is not None or self.reranker_name == "lexical-overlap(forced)":
            return
        if os.environ.get("RERANKER", "").lower() == "lexical":
            self.reranker_name = "lexical-overlap(forced)"
            return
        try:
            from fastembed.rerank.cross_encoder import TextCrossEncoder

            self.reranker = TextCrossEncoder("Xenova/ms-marco-MiniLM-L-6-v2")
            list(self.reranker.rerank("warmup", ["warmup"]))
            self.reranker_name = "Xenova/ms-marco-MiniLM-L-6-v2"
        except Exception as e:
            log.warning("cross-encoder unavailable (%s); lexical rerank fallback", str(e)[:120])
            self.reranker = None
            self.reranker_name = "lexical-overlap(forced)"

    def release(self) -> None:
        """Release the on-disk Qdrant lock (before an index rebuild in this process)."""
        with self._rlock:
            if self.client is not None and self.qdrant_mode == "disk":
                try:
                    self.client.close()
                except Exception:
                    pass
                self._build_memory_qdrant()

    def warm(self) -> None:
        self._load_reranker()

    # ------------------------------------------------------------------ filtering
    def _allowed(self, r: dict, scope: set[str], doc_type: str | None, borrower_ids: list[str] | None) -> bool:
        if r.get("desk_code") not in scope:
            return False
        if doc_type and r.get("doc_type") != doc_type:
            return False
        if borrower_ids and r.get("borrower_id") and r.get("borrower_id") not in borrower_ids:
            return False
        return True

    def _qfilter(self, scope: list[str], doc_type: str | None, borrower_ids: list[str] | None):
        from qdrant_client import models

        must: list[Any] = [models.FieldCondition(key="desk_code", match=models.MatchAny(any=list(scope)))]
        if doc_type:
            must.append(models.FieldCondition(key="doc_type", match=models.MatchValue(value=doc_type)))
        f = models.Filter(must=must)
        if borrower_ids:
            f.should = [models.FieldCondition(key="borrower_id", match=models.MatchAny(any=list(borrower_ids))),
                        models.IsNullCondition(is_null=models.PayloadField(key="borrower_id")),
                        models.IsEmptyCondition(is_empty=models.PayloadField(key="borrower_id"))]
        return f

    def _dense(self, query: str, scope: list[str], doc_type, borrower_ids, limit: int) -> list[tuple[str, float]]:
        if self._vs_databricks():
            return self._dense_databricks(query, scope, doc_type, borrower_ids, limit)
        qv = self.embedder.embed([expand_query(query)])[0].tolist()
        res = self.client.query_points(settings.qdrant_collection, query=qv,
                                       query_filter=self._qfilter(scope, doc_type, borrower_ids),
                                       limit=limit + 5, with_payload=True).points
        out = []
        sset = set(scope)
        for p in res:
            cid = (p.payload or {}).get("chunk_id")
            r = self.chunks.get(cid)
            if r is not None and self._allowed(r, sset, doc_type, borrower_ids):  # defence in depth
                out.append((cid, float(p.score)))
        return out[:limit]

    def _dense_databricks(self, query: str, scope: list[str], doc_type, borrower_ids,
                          limit: int) -> list[tuple[str, float]]:
        from backend.app.rag import databricks_vs

        try:  # over-fetch: borrower scoping (incl. null borrower_id) is applied here, not in the remote filter
            res = databricks_vs.query(expand_query(query), scope, doc_type, limit + 15)
            self.last_dense_error = None
        except Exception as e:  # visible degradation: hybrid continues on BM25, debug() reports the error
            self.last_dense_error = str(e)[:200]
            log.warning("Databricks Vector Search unavailable (%s); dense leg empty", self.last_dense_error)
            return []
        sset, out = set(scope), []
        for cid, score in res:
            r = self.chunks.get(cid)
            if r is not None and self._allowed(r, sset, doc_type, borrower_ids):  # defence in depth
                out.append((cid, score))
        return out[:limit]

    def _bm25(self, query: str, scope: list[str], doc_type, borrower_ids, limit: int) -> list[tuple[str, float]]:
        from rank_bm25 import BM25Okapi

        key = (tuple(sorted(scope)), doc_type, tuple(sorted(borrower_ids or [])))
        if key not in self._bm25_cache:
            sset = set(scope)
            ids = [cid for cid in self.order if self._allowed(self.chunks[cid], sset, doc_type, borrower_ids)]
            self._bm25_cache[key] = (ids, BM25Okapi([self._tokens[c] or ["_"] for c in ids]) if ids else None)
        ids, bm = self._bm25_cache[key]
        if not ids or bm is None:
            return []
        scores = bm.get_scores(tokenize(expand_query(query)))
        idx = np.argsort(-scores)[:limit]
        return [(ids[i], float(scores[i])) for i in idx if scores[i] > 0]

    def _rerank(self, query: str, cids: list[str]) -> dict[str, float]:
        self._load_reranker()
        texts = [f"{self.chunks[c].get('section_path', '')}\n{self.chunks[c].get('text', '')}"[:RERANK_MAX_CHARS] for c in cids]
        if self.reranker is not None:
            try:
                cache = self.__dict__.setdefault("_rr_cache", {})
                todo = [(c, t) for c, t in zip(cids, texts) if (query, c) not in cache]
                if todo:
                    for (c, _), sc in zip(todo, self.reranker.rerank(query, [t for _, t in todo])):
                        cache[(query, c)] = float(sc)
                if len(cache) > 20000:
                    cache.clear()
                return {c: cache.get((query, c), 0.0) for c in cids}
            except Exception as e:
                log.warning("rerank failed (%s); lexical fallback", e)
        q = set(tokenize(query))
        out = {}
        for c, t in zip(cids, texts):
            toks = tokenize(t)
            ts = set(toks)
            sec = set(tokenize(self.chunks[c].get("section_path", "")))
            overlap = len(q & ts) / (len(q) or 1)
            out[c] = round(overlap + 0.5 * len(q & sec) / (len(q) or 1) - 0.0001 * math.log1p(len(toks)), 6)
        return out

    # ------------------------------------------------------------------ public
    def search(self, query: str, scope_desks: list[str], mode: str = "hybrid_rerank", top_k: int = 5,
               doc_type: str | None = None, borrower_ids: list[str] | None = None) -> list[Hit]:
        scope = sorted(set(scope_desks or []))
        if not scope or not query:
            return []
        with self._rlock:
            if mode == "naive_vector":
                dense = self._dense(query, scope, doc_type, borrower_ids, top_k)
                return [self._hit(i + 1, cid, dense_score=s) for i, (cid, s) in enumerate(dense)]
            dense = self._dense(query, scope, doc_type, borrower_ids, CANDIDATES)
            sparse = self._bm25(query, scope, doc_type, borrower_ids, CANDIDATES)
            ds, bs, rrf = dict(dense), dict(sparse), {}
            for lst in (dense, sparse):
                for rank, (cid, _) in enumerate(lst, 1):
                    rrf[cid] = rrf.get(cid, 0.0) + 1.0 / (RRF_K + rank)
            cands = sorted(rrf, key=lambda c: -rrf[c])
            cands = cands[:RERANK_TOP_N]  # cross-encoder only re-scores the fused shortlist (latency budget)
            rr = self._rerank(query, cands) if cands else {}
            ranked = sorted(cands, key=lambda c: (-rr.get(c, 0.0), -rrf[c]))[:top_k]
            return [self._hit(i + 1, c, dense_score=ds.get(c), bm25_score=bs.get(c), rrf_score=round(rrf[c], 6),
                              rerank_score=rr.get(c)) for i, c in enumerate(ranked)]

    def _hit(self, rank: int, cid: str, **scores: Any) -> Hit:
        r = self.chunks[cid]
        inj = r.get("injection_risk_score") or r.get("injection_score") or 0
        flagged = bool(r.get("injection_flagged") or r.get("injection_flag") or (float(inj or 0) >= 0.5))
        pn = r.get("page_num")
        return Hit(rank=rank, chunk_id=cid, doc_id=r.get("doc_id", ""), section_path=r.get("section_path", "") or "",
                   desk_code=r.get("desk_code", "") or "", doc_type=r.get("doc_type", "") or "",
                   borrower_id=r.get("borrower_id"), page_num=int(pn) if pn is not None else None,
                   snippet=_snippet(r.get("text", "")), text=r.get("text", "") or "", injection_flagged=flagged,
                   **{k: (round(v, 6) if isinstance(v, float) else v) for k, v in scores.items()})

    def debug(self, query: str, scope_desks: list[str], top_k: int = 5) -> dict:
        t0 = time.perf_counter()
        naive = self.search(query, scope_desks, "naive_vector", top_k)
        hybrid = self.search(query, scope_desks, "hybrid_rerank", top_k)
        return {"query": query, "naive": [h.public() for h in naive], "hybrid": [h.public() for h in hybrid],
                "scope_desks": sorted(set(scope_desks)), "reranker": self.reranker_name,
                "embedding_backend": self.embedding_backend, "qdrant_mode": self.qdrant_mode,
                "vector_backend": settings.vector_backend, "dense_error": self.last_dense_error,
                "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}


def get_retriever() -> Retriever:
    return Retriever.get()


def _close_on_exit() -> None:  # release the local Qdrant file lock cleanly (avoids noisy __del__ at shutdown)
    inst = getattr(Retriever, "_instance", None)
    client = getattr(inst, "client", None) if inst else None
    if client is not None:
        try:
            client.close()
        except Exception:
            pass


import atexit

atexit.register(_close_on_exit)
