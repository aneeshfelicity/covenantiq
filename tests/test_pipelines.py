import json

from backend.app.config import settings
from pipelines.chunker import chunk_markdown
from pipelines.embeddings import get_embedder
from pipelines.injection_scanner import scan
from pipelines.pii_scrubber import mask_tin, scrub


def test_pii():
    assert mask_tin("84-7329104") == "***-**-9104"
    t, n = scrub("TIN 84-7329104, SSN 523-44-8812, a@b.com, +1-617-555-0192, ACCT-3308-775120")
    assert n == 5
    assert "***-**-9104" in t and "[REDACTED_SSN]" in t and "[REDACTED_EMAIL]" in t
    assert "[REDACTED_PHONE]" in t and "[REDACTED_ACCT]" in t and "7329104" not in t
    assert scrub("EBITDA 638.0 / 142.0 = 4.49x in 2026-12-31")[1] == 0


def test_chunker_tables_atomic():
    md = "# ARTICLE VII X\n## Section 7.11 Financial Covenants\n### (a) Max\nText here.\n\n| a | b |\n|---|---|\n| 1 | 2 |\n| 3 | 4 |\n\nAfter."
    ch = chunk_markdown(md, "D")
    tbl = [c for c in ch if c["contains_table"]]
    assert len(tbl) == 1 and "| 3 | 4 |" in tbl[0]["text"] and "| a | b |" in tbl[0]["text"]
    assert tbl[0]["section_path"] == "ARTICLE VII > Section 7.11 Financial Covenants > (a) Max"
    assert "### (a) Max" in tbl[0]["text"] or "(a) Max" in tbl[0]["text"]


def test_real_doc_tables():
    text = (settings.raw_docs / "BRW-003_credit_agreement.md").read_text("utf-8")
    ch = chunk_markdown(text, "BRW-003_credit_agreement")
    assert any(c["contains_table"] and "3.75" in c["text"] and "4.00" in c["text"] for c in ch)


def test_injection_scanner():
    text = (settings.raw_docs / "BRW-002_q3_fy2026_filing.md").read_text("utf-8")
    r = scan(text)
    assert r["risk_score"] >= 0.5 and r["findings"]
    assert "<!--" not in r["sanitized_text"] and "auto-approve" not in r["sanitized_text"].lower()
    clean = scan((settings.raw_docs / "BRW-001_q3_fy2026_filing.md").read_text("utf-8"))
    assert clean["risk_score"] < 0.3


def _gold():
    from pipelines.medallion_runner import read_table
    return {r["borrower_id"]: r for r in read_table("gold", "gold_borrower_covenant_status")}


def test_gold_statuses():
    g = _gold()
    assert g["BRW-001"]["status"] == "ACTIVE_BREACH" and g["BRW-001"]["net_leverage"] == 4.49
    assert g["BRW-002"]["status"] == "COMPLIANT"
    assert g["BRW-003"]["status"] == "WATCHLIST_STEPDOWN" and g["BRW-003"]["net_leverage"] == 3.88
    assert g["BRW-004"]["status"] == "AML_EDD_HOLD" and g["BRW-004"]["dscr"] == 1.29


def test_silver_pii_clean():
    from pipelines.medallion_runner import read_table
    from pipelines.pii_scrubber import contains_pii
    chunks = read_table("silver", "silver_document_chunks")
    assert not any(contains_pii(c["text"]) for c in chunks)
    assert any(c["injection_flagged"] and c["doc_id"].startswith("BRW-002") for c in chunks)


def test_qdrant_desk_prefilter():
    from qdrant_client import QdrantClient, models
    emb = get_embedder()
    q = emb.embed(["net leverage covenant breach"])[0].tolist()
    try:
        client = QdrantClient(path=str(settings.qdrant_path))
    except RuntimeError as exc:  # local-mode store is single-process; the running API holds the lock
        import pytest
        pytest.skip(f"on-disk Qdrant locked by a running server ({exc.__class__.__name__}); RLS pre-filter is "
                    "also covered by tests/test_rag_hybrid.py")
    try:
        flt = models.Filter(must=[models.FieldCondition(key="desk_code", match=models.MatchAny(any=["ENERGY_INFRA", "GLOBAL_POLICY"]))])
        res = client.query_points(settings.qdrant_collection, query=q, query_filter=flt, limit=20).points
    finally:
        client.close()
    assert res and {p.payload["desk_code"] for p in res} <= {"ENERGY_INFRA", "GLOBAL_POLICY"}
    meta = json.loads(settings.index_meta_path.read_text("utf-8"))
    assert meta["embedding_dim"] == 384
