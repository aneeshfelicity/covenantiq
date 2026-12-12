"""Bronze -> Silver -> Gold medallion pipeline on local Delta Lake + Qdrant/BM25 indexing."""
from __future__ import annotations

import hashlib
import json
import pickle
import re
import time
import warnings
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import pyarrow as pa
from deltalake import DeltaTable, write_deltalake

from backend.app.config import delta_path, settings
from backend.app.tools.covenant_math import evaluate_covenants, to_jsonable
from pipelines.chunker import chunk_markdown
from pipelines.embeddings import get_embedder
from pipelines.injection_scanner import scan
from pipelines.pii_scrubber import mask_tin, scrub

warnings.filterwarnings("ignore", message="Payload indexes have no effect")
FISCAL_PERIOD = "Q3 FY2026"
AS_OF = date(2026, 9, 30)
INJECTION_FLAG_THRESHOLD = 0.5
ROLES = {"ANALYST_ENERGY": ["ENERGY_INFRA"], "ANALYST_HEALTHCARE": ["HEALTHCARE_LIFE_SCI"],
         "COMPLIANCE_2LOD": ["ENERGY_INFRA", "TRANSPORT_SUPPLY", "HEALTHCARE_LIFE_SCI", "TECH_SEMICONDUCTORS"],
         "CREDIT_COMMITTEE_APPROVER": ["ENERGY_INFRA", "TRANSPORT_SUPPLY", "HEALTHCARE_LIFE_SCI", "TECH_SEMICONDUCTORS"]}
ALL_DESKS = ROLES["COMPLIANCE_2LOD"]
_TOK = re.compile(r"[a-z0-9]+(?:\.[0-9]+)*")


def bm25_tokenize(text: str) -> list[str]:
    return _TOK.findall(text.lower())


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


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


def _doc_meta(stem: str, borrowers: dict) -> tuple[str, str, str | None]:
    if stem.startswith("POL-"):
        return "GLOBAL_POLICY", "POLICY", None
    bid = stem.split("_")[0]
    dt = "CREDIT_AGREEMENT" if "credit_agreement" in stem else "BORROWER_FILING"
    return borrowers[bid]["desk_code"], dt, bid


def process_document(doc_id: str, raw_text: str, desk_code: str, doc_type: str, borrower_id: str | None,
                     source_file: str | None = None) -> list[dict]:
    """Silver transform: chunk -> injection scan/sanitize -> PII scrub."""
    out = []
    for c in chunk_markdown(raw_text, doc_id):
        sc = scan(c["text"])
        text, n_pii = scrub(sc["sanitized_text"])
        c.update(text=text, borrower_id=borrower_id, desk_code=desk_code, doc_type=doc_type,
                 pii_redactions=n_pii, injection_risk=float(sc["risk_score"]),
                 injection_flagged=sc["risk_score"] >= INJECTION_FLAG_THRESHOLD,
                 injection_findings=json.dumps([f["type"] for f in sc["findings"]]),
                 source_file=source_file or f"{doc_id}.md", fiscal_period=FISCAL_PERIOD)
        out.append(c)
    return out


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

    chunks: list[dict] = []
    for d in bdocs:
        desk, dtype, bid = _doc_meta(d["doc_id"], loans)
        chunks += process_document(d["doc_id"], d["raw_text"], desk, dtype, bid, d["filename"])

    master = []
    for bid, r in loans.items():
        text = " ".join(d["raw_text"] for d in bdocs if d["doc_id"].startswith(bid)).lower()
        hits = [w["entity_name"] for w in watch if w.get("related_borrower_id") == bid
                and w["status"] == "ACTIVE_HIT" and w["entity_name"].lower() in text]
        master.append({
            "borrower_id": bid, "legal_name": r["legal_name"], "desk_code": r["desk_code"], "sector": r["sector"],
            "facility_name": r["facility_name"], "facility_size_m": float(r["facility_size_m"]),
            "smbc_commitment_m": float(r["smbc_commitment_m"]), "smbc_role": r["smbc_role"],
            "guarantor_name": r["guarantor_name"], "guarantor_tin_masked": mask_tin(r["guarantor_tin"]),
            "signatory_name": r["signatory_name"], "signatory_email_redacted": scrub(r["signatory_email"])[0],
            "signatory_phone_redacted": scrub(r["signatory_phone"])[0],
            "operating_account_redacted": scrub(r["operating_account_number"])[0],
            "internal_rating": r["internal_rating"], "maturity_date": r["maturity_date"],
            "accordion_available": bool(r["accordion_available"]),
            "aml_watchlist_flag": bool(hits), "aml_watchlist_entities": json.dumps(hits)})
    fin_rows = [{**{k: v for k, v in f.items()}, **{c: float(f[c]) for c in f if c.endswith("_m")}} for f in fins]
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
    rules = read_table("silver", "silver_covenant_rules")
    rows = []
    for bid, m in master.items():
        f = fins[bid]
        res = evaluate_covenants(f, [r for r in rules if r["borrower_id"] == bid], AS_OF, aml_flag=m["aml_watchlist_flag"])
        res = to_jsonable(res)
        ra, nl = res["ratios"], next((c for c in res["checks"] if c["metric"] == "net_leverage"), None)
        ns = res["next_stepdown"] or {}
        rows.append({
            "borrower_id": bid, "legal_name": m["legal_name"], "desk_code": m["desk_code"], "sector": m["sector"],
            "fiscal_period": FISCAL_PERIOD, "as_of_date": AS_OF.isoformat(), "smbc_commitment_m": m["smbc_commitment_m"],
            "total_debt_m": f["total_debt_m"], "cash_m": f["cash_m"], "ebitda_m": f["ebitda_m"], "net_debt_m": ra["net_debt"],
            "net_leverage": ra["net_leverage"], "interest_coverage": ra["interest_coverage"],
            "liquidity": ra["liquidity"], "dscr": ra["dscr"],
            "net_leverage_cap": nl["threshold"] if nl else None, "net_leverage_headroom": nl["headroom"] if nl else None,
            "status": res["status"], "equity_cure_required_m": res["equity_cure_required"],
            "next_stepdown_date": ns.get("date"), "next_stepdown_cap": ns.get("cap"),
            "projected_net_leverage": ns.get("projected_net_leverage"), "projected_headroom": ns.get("projected_headroom"),
            "projected_breach": bool(ns.get("projected_breach", False)), "aml_flag": m["aml_watchlist_flag"],
            "requires_hitl_escalation": res["requires_hitl_escalation"], "checks_json": json.dumps(res["checks"]),
            "computed_at": _now()})
    ent = []
    for role, desks in ROLES.items():
        for desk in ALL_DESKS + ["GLOBAL_POLICY"]:
            ok = desk in desks or desk == "GLOBAL_POLICY"
            ent.append({"role": role, "desk_code": desk, "can_read": ok,
                        "can_approve_hitl": role == "CREDIT_COMMITTEE_APPROVER", "max_rows_per_query": 50,
                        "pii_unmasked": False})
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
