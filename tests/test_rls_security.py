"""RLS, anti-oracle, JWT, SQL guard, desk-scoped cache and HITL authorization tests."""
import os

os.environ.setdefault("LLM_MODE", "mock")

import pytest
from fastapi.testclient import TestClient

from backend.app.llm.gateway import cache_key
from backend.app.main import app
from backend.app.security.auth import issue_token, user_for_persona
from backend.app.security.rate_limit import limiter
from backend.app.security.rls import ANTI_ORACLE_HTTP, ROW_CAP
from backend.app.tools import lakehouse_sql as lh


@pytest.fixture(scope="module")
def client():
    limiter.reset()
    with TestClient(app) as c:
        yield c


def H(pid: str) -> dict:
    return {"Authorization": f"Bearer {issue_token(pid)}"}


def test_personas_and_jwt(client):
    personas = {p["persona_id"]: p for p in client.get("/api/v1/auth/personas").json()}
    assert set(personas) == {"maya", "david", "elena", "kenji"}
    assert personas["maya"]["allowed_desks"] == ["ENERGY_INFRA"] and not personas["maya"]["can_approve_hitl"]
    assert personas["kenji"]["can_approve_hitl"] and len(personas["kenji"]["allowed_desks"]) == 4
    tok = client.post("/api/v1/auth/switch-persona", json={"persona_id": "david"}).json()["token"]
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok}"}).json()
    assert me["role"] == "ANALYST_HEALTHCARE" and me["allowed_desks"] == ["HEALTHCARE_LIFE_SCI"]


def test_missing_or_invalid_token_denied(client):
    assert client.get("/api/v1/borrowers").status_code == 401
    bad = issue_token("kenji")[:-4] + "AAAA"
    assert client.get("/api/v1/borrowers", headers={"Authorization": f"Bearer {bad}"}).status_code == 401


def test_borrower_list_is_desk_filtered(client):
    maya = client.get("/api/v1/borrowers", headers=H("maya")).json()
    assert [b["borrower_id"] for b in maya] == ["BRW-001"]
    kenji = client.get("/api/v1/borrowers", headers=H("kenji")).json()
    assert len(kenji) == 4


def test_anti_oracle_404_identical_for_missing_and_unauthorized(client):
    unauthorized = client.get("/api/v1/borrowers/BRW-003/covenants", headers=H("maya"))
    missing = client.get("/api/v1/borrowers/BRW-999/covenants", headers=H("maya"))
    assert unauthorized.status_code == missing.status_code == 404
    assert unauthorized.json() == missing.json() == {"detail": ANTI_ORACLE_HTTP}
    assert unauthorized.content == missing.content
    ok = client.get("/api/v1/borrowers/BRW-001/covenants", headers=H("maya"))
    assert ok.status_code == 200 and ok.json()["evaluation"]["ratios"]["net_leverage"] == 4.49
    s1 = client.post("/api/v1/borrowers/BRW-003/stress-test", json={"ebitda_shock_pct": -10, "rate_shock_bps": 100},
                     headers=H("maya"))
    assert s1.status_code == 404 and s1.json() == {"detail": ANTI_ORACLE_HTTP}


def test_stress_test_endpoint_and_bounds(client):
    r = client.post("/api/v1/borrowers/BRW-001/stress-test", json={"ebitda_shock_pct": -10, "rate_shock_bps": 100},
                    headers=H("maya")).json()
    assert r["inputs"]["ebitda_after"] == 127.8 and r["after"]["ratios"]["net_leverage"] == 4.99
    assert "interest_coverage" in r["new_breaches"]
    bad = client.post("/api/v1/borrowers/BRW-001/stress-test", json={"ebitda_shock_pct": -80, "rate_shock_bps": 100},
                      headers=H("maya"))
    assert bad.status_code == 422


def test_row_cap_enforced():
    kenji = user_for_persona("kenji")
    t = lh.get_table(kenji, "silver", "silver_document_chunks", limit=500)
    assert t["row_count"] <= ROW_CAP and t["rls_applied"]
    q = lh.query(kenji, "SELECT chunk_id FROM silver_document_chunks LIMIT 1000")
    assert q["row_count"] == ROW_CAP


def test_sql_rls_views_bind_to_user_desks():
    maya = user_for_persona("maya")
    rows = lh.query(maya, "SELECT borrower_id, desk_code FROM v_gold_status")["rows"]
    assert {r["borrower_id"] for r in rows} == {"BRW-001"}
    chunks = lh.query(maya, "SELECT DISTINCT desk_code FROM silver_document_chunks")["rows"]
    assert {r["desk_code"] for r in chunks} <= {"ENERGY_INFRA", "GLOBAL_POLICY"}
    fin = lh.query(maya, "SELECT borrower_id FROM silver_borrower_financials")["rows"]
    assert {r["borrower_id"] for r in fin} == {"BRW-001"}


@pytest.mark.parametrize("sql", [
    "DROP TABLE gold_borrower_covenant_status",
    "SELECT * FROM bronze_documents",
    "SELECT raw_payload FROM silver_borrower_master",
    "SELECT 1; DROP TABLE x",
    "DELETE FROM v_gold_status",
    "SELECT * FROM read_csv('C:/Windows/win.ini')",
    "ATTACH 'x.db' AS x",
])
def test_sql_guard_rejects(sql):
    with pytest.raises(lh.SQLGuardError):
        lh.query(user_for_persona("kenji"), sql)


def test_sql_guard_via_api(client):
    r = client.post("/api/v1/lakehouse/query", json={"sql": "DROP TABLE gold_borrower_covenant_status"},
                    headers=H("kenji"))
    assert r.status_code == 400


def test_bronze_raw_columns_withheld_and_rls(client):
    r = client.get("/api/v1/lakehouse/bronze/bronze_loan_exposures?limit=50", headers=H("maya")).json()
    assert "raw_payload" not in r["columns"] and "raw_payload" in r["withheld_columns"]
    assert all(row["desk_code"] == "ENERGY_INFRA" for row in r["rows"])
    s = client.get("/api/v1/lakehouse/silver/silver_borrower_master", headers=H("maya")).json()
    assert "guarantor_tin_masked" in s["masked_columns"]


def test_desk_scoped_cache_key_differs_per_desk():
    q = "What is the net leverage covenant?"
    a = cache_key(["ENERGY_INFRA"], "v2_grounded_strict", "primary", "hybrid_rerank", q)
    b = cache_key(["HEALTHCARE_LIFE_SCI"], "v2_grounded_strict", "primary", "hybrid_rerank", q)
    a2 = cache_key(["ENERGY_INFRA"], "v2_grounded_strict", "primary", "hybrid_rerank", "  what is the NET leverage covenant ")
    assert a != b and a == a2
    assert a != cache_key(["ENERGY_INFRA"], "v1_baseline", "primary", "hybrid_rerank", q)


def test_hitl_decide_forbidden_for_analyst(client):
    r = client.post("/api/v1/hitl/APR-doesnotexist/decide", json={"decision": "APPROVED", "comment": ""},
                    headers=H("maya"))
    assert r.status_code == 403
    assert client.get("/api/v1/audit", headers=H("maya")).status_code == 403
    assert client.get("/api/v1/audit?limit=5", headers=H("elena")).status_code == 200


def test_mcp_execute_governed(client):
    names = {t["name"] for t in client.get("/api/v1/mcp/tools").json()}
    assert {"search_credit_policies", "get_borrower_covenant_status", "run_covenant_stress_test",
            "draft_credit_memo_section"} <= names
    r = client.post("/api/v1/mcp/execute", json={"tool": "get_borrower_covenant_status",
                                                 "args": {"borrower_id": "BRW-003"}}, headers=H("maya"))
    assert r.status_code == 404 and r.json() == {"detail": ANTI_ORACLE_HTTP}


def test_health(client):
    h = client.get("/health").json()
    assert h["status"] == "ok" and h["llm_mode"] == "mock"
    assert client.get("/api/v1/health").status_code == 200
