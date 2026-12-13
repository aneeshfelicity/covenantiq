"""Mosaic AI Vector Search dense retrieval for VECTOR_BACKEND=databricks (REST via httpx; transport is injectable).

The index is a Delta Sync index over silver_document_chunks with Databricks-managed embeddings
(databricks-gte-large-en). Every query carries a mandatory desk_code pre-filter; the retriever re-checks each hit
against the caller's scope (defence in depth) before fusion.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from backend.app.config import settings

TIMEOUT_S = 20.0
Transport = Callable[[str, dict], dict]
_transport: Transport | None = None


class VectorSearchError(RuntimeError):
    pass


def set_transport(fn: Transport | None) -> None:
    """Test seam: fn(index_name, request_json) -> response_json."""
    global _transport
    _transport = fn


def _http(index: str, body: dict) -> dict:
    import httpx

    host = settings.databricks_host.rstrip("/")
    if not host.startswith("http"):
        host = "https://" + host
    token = settings.databricks_token.get_secret_value()
    if not (host and token):
        raise VectorSearchError("VECTOR_BACKEND=databricks needs DATABRICKS_HOST and DATABRICKS_TOKEN.")
    r = httpx.post(f"{host}/api/2.0/vector-search/indexes/{index}/query", json=body,
                   headers={"Authorization": f"Bearer {token}"}, timeout=TIMEOUT_S)
    if r.status_code >= 400:
        raise VectorSearchError(f"Vector Search query failed: HTTP {r.status_code} {r.text[:200]}")
    return r.json()


def build_filters(scope: list[str], doc_type: str | None) -> dict[str, Any]:
    if not scope:
        raise VectorSearchError("refusing an unscoped vector query")
    f: dict[str, Any] = {"desk_code": sorted(set(scope))}
    if doc_type:
        f["doc_type"] = doc_type
    return f


def query(query_text: str, scope: list[str], doc_type: str | None, num_results: int) -> list[tuple[str, float]]:
    body = {"query_text": query_text, "columns": ["chunk_id", "desk_code"], "num_results": int(num_results),
            "filters_json": json.dumps(build_filters(scope, doc_type)), "query_type": "ANN"}
    res = (_transport or _http)(settings.databricks_vs_index_name, body)
    cols = [c.get("name") for c in (res.get("manifest") or {}).get("columns", [])]
    rows = (res.get("result") or {}).get("data_array") or []
    ci = cols.index("chunk_id") if "chunk_id" in cols else 0
    si = cols.index("score") if "score" in cols else len(cols) - 1
    sset = set(scope)
    di = cols.index("desk_code") if "desk_code" in cols else None
    out = []
    for r in rows:
        if di is not None and r[di] not in sset:  # never trust the remote filter alone
            continue
        out.append((str(r[ci]), float(r[si])))
    return out
