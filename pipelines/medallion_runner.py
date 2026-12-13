"""Bronze -> Silver -> Gold medallion pipeline on local Delta Lake + Qdrant/BM25 indexing."""
from __future__ import annotations

import hashlib
import json
import pickle
import re
import time
import warnings
from pathlib import Path

import numpy as np
import pyarrow as pa
from deltalake import DeltaTable, write_deltalake

from backend.app.config import delta_path, settings
from pipelines.embeddings import get_embedder
from pipelines.medallion_core import (  # noqa: F401  (re-exported for callers)
    ALL_DESKS,
    AS_OF,
    FISCAL_PERIOD,
    INJECTION_FLAG_THRESHOLD,
    ROLES,
    gold_entitlement_rows,
    gold_status_rows,
    process_document,
    silver_chunks,
    silver_financials,
    silver_master,
)
from pipelines.medallion_core import doc_meta as _doc_meta  # noqa: F401
from pipelines.medallion_core import now_iso as _now

warnings.filterwarnings("ignore", message="Payload indexes have no effect")
_TOK = re.compile(r"[a-z0-9]+(?:\.[0-9]+)*")


def bm25_tokenize(text: str) -> list[str]:
    return _TOK.findall(text.lower())


def _read_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8"))


def write_table(layer: str, table: str, rows: list[dict]) -> int:
    t = pa.Table.from_pylist(rows)
    fixed = [pa.field(f.name, pa.string()) if pa.types.is_null(f.type) else f for f in t.schema]
    t = t.cast(pa.schema(fixed))
    p = delta_path(layer, table)
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        write_deltalake(str(p), t, mode="overwrite", schema_mode="overwrite")
    except TypeError:
        write_deltalake(str(p), t, mode="overwrite", overwrite_schema=True)
    return DeltaTable(str(p)).version()


def read_table(layer: str, table: str) -> list[dict]:
    return DeltaTable(str(delta_path(layer, table))).to_pyarrow_table().to_pylist()


def build_indexes(chunks: list[dict] | None = None, verbose: bool = False) -> dict:
    """(Re)build Qdrant collection, BM25 corpus and embedding cache from silver_document_chunks."""
    from qdrant_client import QdrantClient, models

    chunks = chunks if chunks is not None else read_table("silver", "silver_document_chunks")
    emb = get_embedder()
    ids = [c["chunk_id"] for c in chunks]
    vecs = emb.embed([c["text"] for c in chunks]) if chunks else np.zeros((0, emb.dim), np.float32)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    np.save(settings.embeddings_path, vecs)
    settings.embedding_ids_path.write_text(json.dumps(ids), encoding="utf-8")
    with open(settings.bm25_path, "wb") as f:
        pickle.dump({"ids": ids, "corpus": [bm25_tokenize(c["text"]) for c in chunks]}, f)

    qdrant_ok = True
    try:
        import shutil
        # Windows local-mode delete_collection can leave stale points on disk: rebuild the store from scratch.
        shutil.rmtree(settings.qdrant_path, ignore_errors=True)
        client = QdrantClient(path=str(settings.qdrant_path))
        try:
            col = settings.qdrant_collection
            if client.collection_exists(col):
                client.delete_collection(col)
            client.create_collection(col, vectors_config=models.VectorParams(size=emb.dim, distance=models.Distance.COSINE))
            for fld in ("desk_code", "borrower_id", "doc_type"):
                client.create_payload_index(col, fld, models.PayloadSchemaType.KEYWORD)
            points = [models.PointStruct(id=i, vector=vecs[i].tolist(), payload={**c})
                      for i, c in enumerate(chunks)]
            for s in range(0, len(points), 64):
                client.upsert(col, points=points[s:s + 64])
        finally:
            client.close()
    except Exception as exc:
        qdrant_ok = False
        print(f"[index] Qdrant local index failed ({exc}); runtime will use in-memory fallback")
    meta = {"embedding_backend": emb.name, "embedding_dim": emb.dim, "chunk_count": len(chunks),
            "collection": settings.qdrant_collection, "qdrant_persisted": qdrant_ok, "built_at": _now(),
            "bm25_tokenizer": "bm25_tokenize"}
    settings.index_meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def run_bronze() -> dict:
    ts = _now()
    loans = _read_json(settings.raw_feeds / "loan_exposures.json")
    fins = _read_json(settings.raw_feeds / "borrower_financials.json")
    docs = []
    for p in sorted(settings.raw_docs.glob("*.md")):
        txt = p.read_text(encoding="utf-8")
        docs.append({"doc_id": p.stem, "filename": p.name, "raw_text": txt, "size_bytes": len(txt.encode()),
                     "content_hash": hashlib.sha256(txt.encode()).hexdigest(), "ingested_at": ts})
    v = {}
    v["bronze_loan_exposures"] = write_table("bronze", "bronze_loan_exposures", [
        {"borrower_id": r["borrower_id"], "raw_payload": json.dumps(r), "source_file": "loan_exposures.json", "ingested_at": ts} for r in loans])
    v["bronze_borrower_financials"] = write_table("bronze", "bronze_borrower_financials", [
        {"borrower_id": r["borrower_id"], "fiscal_period": r["fiscal_period"], "raw_payload": json.dumps(r),
         "source_file": "borrower_financials.json", "ingested_at": ts} for r in fins])
    v["bronze_documents"] = write_table("bronze", "bronze_documents", docs)
    return v


def run_silver() -> dict:
    loans = {json.loads(r["raw_payload"])["borrower_id"]: json.loads(r["raw_payload"]) for r in read_table("bronze", "bronze_loan_exposures")}
    fins = [json.loads(r["raw_payload"]) for r in read_table("bronze", "bronze_borrower_financials")]
    rules = _read_json(settings.raw_feeds / "covenant_rules.json")
    watch = _read_json(settings.raw_feeds / "aml_watchlist.json")
    bdocs = read_table("bronze", "bronze_documents")

    chunks = silver_chunks(bdocs, loans)
    master = silver_master(loans, bdocs, watch)
    fin_rows = silver_financials(fins)
    v = {
        "silver_borrower_master": write_table("silver", "silver_borrower_master", master),
        "silver_borrower_financials": write_table("silver", "silver_borrower_financials", fin_rows),
        "silver_covenant_rules": write_table("silver", "silver_covenant_rules", rules),
        "silver_document_chunks": write_table("silver", "silver_document_chunks", chunks),
    }
    return v


def run_gold() -> dict:
    master = {r["borrower_id"]: r for r in read_table("silver", "silver_borrower_master")}
    fins = {r["borrower_id"]: r for r in read_table("silver", "silver_borrower_financials")}
    rows = gold_status_rows(master, fins, read_table("silver", "silver_covenant_rules"))
    ent = gold_entitlement_rows()
    return {"gold_borrower_covenant_status": write_table("gold", "gold_borrower_covenant_status", rows),
            "gold_rls_desk_entitlements": write_table("gold", "gold_rls_desk_entitlements", ent)}


def run_all(verbose: bool = True) -> dict:
    t0 = time.time()
    out = {"bronze": run_bronze()}
    out["silver"] = run_silver()
    out["gold"] = run_gold()
    out["index"] = build_indexes(verbose=verbose)
    out["seconds"] = round(time.time() - t0, 1)
    return out


def ingest_document(text: str, filename: str, desk_code: str, doc_type: str, borrower_id: str | None = None,
                    progress_cb=None) -> dict:
    """Append a new document to bronze/silver and rebuild indexes (used by the upload job)."""
    cb = progress_cb or (lambda pct, msg="": None)
    doc_id = Path(filename).stem
    cb(5, "bronze: storing raw document")
    bronze = [r for r in read_table("bronze", "bronze_documents") if r["doc_id"] != doc_id]
    bronze.append({"doc_id": doc_id, "filename": filename, "raw_text": text, "size_bytes": len(text.encode()),
                   "content_hash": hashlib.sha256(text.encode()).hexdigest(), "ingested_at": _now()})
    write_table("bronze", "bronze_documents", bronze)
    cb(25, "silver: scanning, scrubbing, chunking")
    new = process_document(doc_id, text, desk_code, doc_type, borrower_id, filename)
    chunks = [c for c in read_table("silver", "silver_document_chunks") if c["doc_id"] != doc_id] + new
    keys = list(new[0].keys()) if new else []
    for c in chunks:  # align columns for older rows
        for k in keys:
            c.setdefault(k, None)
    write_table("silver", "silver_document_chunks", chunks)
    cb(50, "gold: embedding and indexing")
    meta = build_indexes(chunks)
    cb(100, "done")
    return {"doc_id": doc_id, "chunks": len(new), "pii_redactions": sum(c["pii_redactions"] for c in new),
            "injection_flagged_chunks": sum(1 for c in new if c["injection_flagged"]),
            "max_injection_risk": max((c["injection_risk"] for c in new), default=0.0),
            "embedding_backend": meta["embedding_backend"]}
