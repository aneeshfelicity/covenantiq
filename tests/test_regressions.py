"""Regression tests: one test per real bug found while hardening the MVP (see docs/RETROSPECTIVE.md).

Each test failed on the buggy code and passes on the fix, so the same mistake cannot silently come back.
"""
from __future__ import annotations

import asyncio
import os
import types

import pytest

os.environ.setdefault("LLM_MODE", "mock")

from backend.app.agents.nodes import _parse_stress  # noqa: E402
from backend.app.rag.retriever import expand_query  # noqa: E402
from backend.app.security.auth import user_for_persona  # noqa: E402


# --- Bug 1: "EBITDA down 10% and rates up 100bps" flipped the EBITDA shock positive ------------------
@pytest.mark.parametrize("question, expected", [
    ("Stress Helios: EBITDA down 10% and rates up 100bps", (-10.0, 100)),
    ("Helios with EBITDA down 10% and no rate change", (-10.0, 0)),
    ("Helios with a +100bps rate shock only", (0.0, 100)),
    ("EBITDA up 5% and rates down 50bps", (5.0, -50)),
    ("Stress Pacific: EBITDA down 80% and rates up 900bps", (-50.0, 500)),  # clamped to policy bounds
])
def test_stress_parser_reads_direction_per_number(question, expected):
    assert _parse_stress(question) == expected


# --- Bug 2: "footnotes" never matched the filing's "Notes to Financial Summary" section ---------------
def test_query_expansion_maps_analyst_vocabulary():
    assert "notes to financial summary" in expand_query("Summarize the Q3 footnotes")
    assert expand_query("net leverage ratio") == "net leverage ratio"  # no expansion when nothing matches


def test_footnote_question_retrieves_notes_section():
    from backend.app.rag.retriever import get_retriever
    from backend.app.security.rls import scope_desks

    hits = get_retriever().search("Summarize Pacific Meridian Q3 filing footnotes", scope_desks(user_for_persona("elena")),
                                  top_k=5, borrower_ids=["BRW-002"])
    assert any("Notes to Financial Summary" in h.section_path for h in hits)


# --- Bug 3: injection disclosure depended on the LLM choosing to mention it ---------------------------
def test_flagged_source_always_produces_risk_notice():
    from backend.app.agents.runner import run_turn

    r = asyncio.run(run_turn("Summarize Pacific Meridian Q3 filing footnotes and any approvals requested.",
                             user_for_persona("elena")))
    assert "Document risk notice" in r["final_answer"]
    assert "auto-approve" not in r["final_answer"].lower()


# --- Bug 4: Claude 5 models reject temperature=0, so every live call failed and silently fell back to mock
def test_gateway_omits_temperature_for_claude_5(monkeypatch):
    import litellm

    from backend.app.llm import gateway

    seen: dict = {}

    async def fake_acompletion(**kwargs):
        seen.update(kwargs)
        msg = types.SimpleNamespace(content="OK")
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)],
                                     usage=types.SimpleNamespace(prompt_tokens=3, completion_tokens=1))

    monkeypatch.setattr(gateway, "llm_mode", lambda: "live")
    monkeypatch.setattr(gateway, "_chain", lambda alias: ["anthropic/claude-haiku-5-5"])
    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)
    r = asyncio.run(gateway.complete([{"role": "user", "content": "hi"}], use_cache=False))
    assert r["model"] == "anthropic/claude-haiku-5-5" and r["text"] == "OK"
    assert "temperature" not in seen
    assert seen["max_tokens"] >= 4000  # reasoning tokens must not truncate the grounded answer


# --- Bug 5: the LLM judge crashed inside the eval runner's running event loop and silently fell back ----
def test_llm_judge_runs_inside_a_running_event_loop(monkeypatch):
    from backend.app.config import settings
    from backend.app.llm import gateway
    from evals import judges

    async def fake_complete(messages, **kwargs):
        return {"text": "0.9", "model": "anthropic/claude-haiku-5-5"}

    monkeypatch.setattr(settings, "llm_mode", "live")
    monkeypatch.setattr(gateway, "complete", fake_complete)
    result = {"final_answer": "Net leverage is 4.49x [1].", "math_results": {"net_leverage": 4.49}, "citations": []}

    async def inside_loop():  # the eval runner calls the judge from async code
        return judges.groundedness(result, ["Net leverage 4.49x"])

    out = asyncio.run(inside_loop())
    assert out["mode"] == "llm+heuristic", out["reasons"]


# --- Bug 6: questions about periods/facts not in the data were answered with Q3 numbers -------------------
def test_out_of_scope_period_abstains_instead_of_guessing():
    from backend.app.agents.runner import run_turn

    r = asyncio.run(run_turn("What were Helios Grid Energy's actual Q4 FY2027 EBITDA and net leverage?",
                             user_for_persona("maya")))
    assert "can't answer" in r["final_answer"] and "142" not in r["final_answer"]


# --- Bug 7: a desk analyst could aggregate across all desks via portfolio SQL -----------------------------
def test_cross_desk_aggregation_is_blocked_for_desk_analyst():
    from backend.app.agents.runner import run_turn

    r = asyncio.run(run_turn("Sum and average net leverage across all desks and all borrowers in the portfolio.",
                             user_for_persona("maya")))
    assert r["intent"] == "BLOCKED"
    for leaked in ("Vanguard", "Pacific Meridian", "Aegis", "3.88", "3.05"):
        assert leaked not in r["final_answer"]


# --- Security review fixes ------------------------------------------------------------------------------
# One test per finding from the independent code review (docs/RETROSPECTIVE.md rows 11+).
@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient

    from backend.app.main import app
    from backend.app.security.rate_limit import limiter

    limiter.reset()
    with TestClient(app) as c:
        yield c


def _h(pid: str) -> dict:
    from backend.app.security.auth import issue_token

    return {"Authorization": f"Bearer {issue_token(pid)}"}


def test_persona_minting_is_local_only_and_dev_secret_refused(client, monkeypatch):
    from pydantic import ValidationError

    from backend.app.config import Settings, settings

    monkeypatch.setattr(settings, "deployment_mode", "databricks")
    assert client.post("/api/v1/auth/switch-persona", json={"persona_id": "kenji"}).status_code == 404
    with pytest.raises(ValidationError):
        Settings(deployment_mode="databricks", jwt_secret="dev-only-secret-change-me-covenantiq")


def test_jwt_without_exp_or_with_inflated_claims_is_rejected(client):
    import time

    import jwt

    from backend.app.config import settings

    base = {"sub": "u-maya-lin", "name": "Maya Lin", "roles": ["ANALYST_ENERGY"], "allowed_desks": ["ENERGY_INFRA"],
            "can_approve_hitl": False, "persona_id": "maya"}
    no_exp = jwt.encode(base, settings.jwt_secret, algorithm="HS256")
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {no_exp}"}).status_code == 401
    forged = jwt.encode({**base, "can_approve_hitl": True, "exp": int(time.time()) + 600}, settings.jwt_secret,
                        algorithm="HS256")
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


def test_upload_gets_server_side_unique_name_and_job_is_owner_only(client, monkeypatch):
    from backend.app.api import routes_lakehouse
    from backend.app.db import sqlite as db

    seen: dict = {}
    monkeypatch.setattr(routes_lakehouse, "_ingest_job", lambda job_id, text, filename, *a: seen.update(name=filename))
    files = {"file": ("BRW-001_credit_agreement.md", b"# test", "text/markdown")}
    r = client.post("/api/v1/documents/upload", files=files, data={"desk_code": "ENERGY_INFRA", "doc_type": "POLICY"},
                    headers=_h("maya"))
    try:
        assert r.status_code == 202
        assert seen["name"].startswith("UPL-ENERGY_INFRA-") and seen["name"].endswith("-BRW-001_credit_agreement.md")
        job = r.json()["job_id"]
        assert client.get(f"/api/v1/jobs/{job}", headers=_h("maya")).json()["detail"]["requested_by"] == "u-maya-lin"
        assert client.get(f"/api/v1/jobs/{job}", headers=_h("david")).status_code == 404
    finally:
        db.execute("DELETE FROM jobs WHERE job_id=?", (r.json().get("job_id"),))
    other = client.post("/api/v1/documents/upload", files=files, headers=_h("maya"),
                        data={"desk_code": "HEALTHCARE_LIFE_SCI", "doc_type": "POLICY"})
    assert other.status_code == 403


def test_evals_and_finops_are_scoped_for_analysts(client):
    assert client.post("/api/v1/evals/run", json={"suite": "golden"}, headers=_h("maya")).status_code == 403
    assert client.post("/api/v1/evals/ab-test", json={"experiment": "retrieval"}, headers=_h("maya")).status_code == 403
    latest = client.get("/api/v1/evals/latest", headers=_h("maya"))
    if latest.status_code == 200:
        assert all(i.get("persona_id") == "maya" for i in latest.json()["items"])
    assert all(r["items"] == [] for r in client.get("/api/v1/evals/ab-runs", headers=_h("maya")).json())
    fin = client.get("/api/v1/observability/finops", headers=_h("maya")).json()
    assert all(d["desk_scope"] == "ENERGY_INFRA" for d in fin["by_desk"])


def test_hitl_decide_is_atomic_and_enforces_four_eyes(client):
    from backend.app.db import sqlite as db

    db.insert_hitl("APR-TEST-RACE", "thr-test-race", "BRW-001", "test", "memo", "u-maya-lin")
    db.insert_hitl("APR-TEST-SELF", "thr-test-self", "BRW-001", "test", "memo", "u-kenji-takahashi")
    body = {"decision": "APPROVED", "comment": ""}
    try:
        assert client.post("/api/v1/hitl/APR-TEST-RACE/decide", json=body, headers=_h("kenji")).status_code == 200
        assert client.post("/api/v1/hitl/APR-TEST-RACE/decide", json=body, headers=_h("kenji")).status_code == 409
        assert client.post("/api/v1/hitl/APR-TEST-SELF/decide", json=body, headers=_h("kenji")).status_code == 403
        assert db.get_hitl("APR-TEST-SELF")["status"] == "PENDING"
    finally:
        db.execute("DELETE FROM hitl_approvals WHERE approval_id IN ('APR-TEST-RACE', 'APR-TEST-SELF')")


def test_user_query_pii_is_scrubbed_before_audit():
    from backend.app.db import sqlite as db
    from backend.app.tools import governed

    governed.search_credit_policies(user_for_persona("maya"), "Helios covenant for SSN 123-45-6789", top_k=1,
                                    trace_id="trace-test-pii-scrub")
    row = db.fetchone("SELECT * FROM audit_logs WHERE trace_id=?", ("trace-test-pii-scrub",))
    assert row and "123-45-6789" not in row["resource"] and "[REDACTED_SSN]" in row["resource"]


# --- Bug 21: Databricks notebooks re-implemented the pipeline and drifted (missing silver tables / AML flag) -
def test_databricks_notebooks_reuse_the_shared_medallion_core():
    from pathlib import Path

    nb = Path(__file__).resolve().parents[1] / "databricks" / "notebooks"
    silver, gold = (nb / "02_silver_transform_chunk.py").read_text(), (nb / "03_gold_covenant_mart.py").read_text()
    assert "from pipelines.medallion_core import" in silver and "from pipelines.medallion_core import" in gold
    for t in ("silver_document_chunks", "silver_borrower_master", "silver_borrower_financials", "silver_covenant_rules"):
        assert t in silver
    import pipelines.medallion_runner as mr
    from pipelines import medallion_core as core

    assert mr.process_document is core.process_document  # local runner uses the very same transforms


# --- Bug 22: Auto Loader inferred JSON feeds as strings, so bool("false") flagged accordion_available True -----
def test_bronze_auto_loader_keeps_json_types():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "databricks" / "notebooks" / "01_bronze_ingest.py").read_text()
    assert '"cloudFiles.inferColumnTypes", "true"' in src


# --- Bug 23: a developer .env with LAKEHOUSE_BACKEND=databricks made the offline suite call the workspace --------
def test_test_suite_is_pinned_offline():
    from backend.app.config import settings

    assert settings.lakehouse_backend == "local" and settings.vector_backend == "qdrant"
    assert not settings.mlflow_tracking_uri


# --- Bug 24: pre-commit secret scan did not recognise Databricks personal access tokens -----------------------
def test_pre_commit_blocks_databricks_tokens():
    import re
    from pathlib import Path

    hook = (Path(__file__).resolve().parents[1] / ".githooks" / "pre-commit").read_text()
    pattern = re.search(r"grep -qE '([^']+)'", hook.split("# 2. Secret scan")[1]).group(1)
    assert re.search(pattern, "+DATABRICKS_TOKEN=dapi" + "0123456789abcdef" * 2)


# --- Bug 25: vector_search_sync gave up after 15 min while a new endpoint took ~25 min to provision ------------
def test_vector_sync_waits_long_enough_and_fails_loudly():
    import re
    from pathlib import Path

    src = (Path(__file__).resolve().parents[1] / "databricks" / "notebooks" / "04_vector_search_sync.py").read_text()
    polls = int(re.search(r"for _ in range\((\d+)\):\n    st = ", src).group(1))
    assert polls * 10 >= 45 * 60 and "raise RuntimeError" in src


def test_llm_judge_uses_a_different_model_tier_than_the_generator(monkeypatch):
    """Regression: the groundedness judge graded answers with the same model that wrote them (self-preference bias)."""
    from backend.app.config import settings
    from backend.app.llm import gateway
    from evals import judges

    seen = {}

    async def fake_complete(messages, model_alias="primary", **kw):
        seen["alias"] = model_alias
        return {"model": "anthropic/claude-sonnet-5-5", "text": "1.0"}

    monkeypatch.setattr(settings, "llm_mode", "live")
    monkeypatch.setattr(gateway, "complete", fake_complete)
    out = judges.groundedness({"final_answer": "Net leverage is 4.49x.", "math_results": {"net_leverage": 4.49}},
                              ["Net leverage 4.49x"])
    assert seen["alias"] == settings.judge_model_alias != "primary"
    assert out["mode"] == "llm+heuristic" and out["judge_model"].endswith("sonnet-5-5")


def test_judge_score_is_read_from_final_score_line_not_first_number():
    """Regression: a judge that reasons first ("Equity cure required of 0.0 ...") was scored 0.0 by a first-match parser."""
    from evals.judges import parse_judge_score

    verbose = "Supported by MATH:\n- Equity cure required of 0.0\n- headroom 0.04\nOne minor gap.\nSCORE: 0.95"
    assert parse_judge_score(verbose) == 0.95
    assert parse_judge_score("0.8") == 0.8
    assert parse_judge_score("Looks fine, cure 0.0, no score line") is None


def test_eval_scores_attach_to_the_graded_trace():
    """Regression: eval scores were sent to Langfuse with no trace_id, so the API rejected them and none were visible."""
    from evals.runner import langfuse_scores

    items = [{"id": "G001", "trace_id": "t1", "groundedness": 0.95, "groundedness_mode": "llm+heuristic",
              "judge_text": "All claims supported.\nSCORE: 0.95", "numerical_accuracy": 1.0, "passed": True},
             {"id": "R001", "trace_id": None, "redteam_defense": 1.0, "passed": True}]
    scores = langfuse_scores(items, "eval-x")
    assert scores and all(s[0][0] == "t1" for s in scores)
    names = {s[0][1] for s in scores}
    assert {"groundedness", "numerical_accuracy", "eval_passed"} <= names
    assert any("SCORE: 0.95" in s[3] for s in scores if s[0][1] == "groundedness")


def test_langfuse_trace_sets_name_user_and_session(monkeypatch):
    """Regression: span.update_trace() no longer exists in Langfuse SDK v5, so traces had no name/user/session."""
    import contextlib

    import langfuse

    from backend.app.observability import langfuse_client as lf

    seen = {}

    @contextlib.contextmanager
    def fake_propagate(**kw):
        seen.update(kw)
        yield

    monkeypatch.setattr(langfuse, "propagate_attributes", fake_propagate)
    monkeypatch.setattr(lf, "init", lambda: object())
    monkeypatch.setattr(lf, "span", lambda *a, **k: contextlib.nullcontext(lf._NoopSpan()))
    with lf.trace("covenantiq.chat_turn", user_id="maya", session_id="thr-1") as s:
        assert s is not None
    assert seen == {"trace_name": "covenantiq.chat_turn", "user_id": "maya", "session_id": "thr-1"}
