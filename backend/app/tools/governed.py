"""Shared governed service layer (contract §5): used by REST, MCP, agents and evals. Every call is audited."""
from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Any

from backend.app.db import sqlite as db
from backend.app.rag.schemas import Citation
from backend.app.security.guardrails import scrub_for_egress
from backend.app.security.rls import ROW_CAP, NotFoundAntiOracle, assert_borrower_access, scope_desks
from backend.app.tools import covenant_math as cm
from backend.app.tools import lakehouse_sql as lh
from backend.app.tools.memo_builder import build_memo

AS_OF = date(2026, 9, 30)
MEMO_SECTIONS = ("full", "executive_summary", "covenant_analysis", "stress_test", "recommendation")


def _uid(user: Any) -> str:
    return getattr(user, "user_id", "unknown")


# ------------------------------------------------------------------ internal data access (no RLS: callers enforce)
def _gold(bid: str) -> dict | None:
    for r in lh.read_rows("gold", "gold_borrower_covenant_status"):
        if r["borrower_id"] == bid:
            r = dict(r)
            if isinstance(r.get("checks_json"), str):
                try:
                    r["checks"] = json.loads(r.pop("checks_json"))
                except Exception:
                    pass
            return r
    return None


def _fin(bid: str) -> dict:
    for r in lh.read_rows("silver", "silver_borrower_financials"):
        if r["borrower_id"] == bid:
            return dict(r)
    raise NotFoundAntiOracle()


def _rules(bid: str) -> list[dict]:
    return [dict(r) for r in lh.read_rows("silver", "silver_covenant_rules") if r["borrower_id"] == bid]


def _aml(bid: str) -> bool:
    g = _gold(bid) or {}
    if g.get("aml_flag") is not None:
        return bool(g.get("aml_flag"))
    return bool(lh.borrower_master().get(bid, {}).get("aml_watchlist_flag"))


def evaluate_borrower(bid: str) -> dict:
    """Deterministic covenant evaluation (Decimal) -> JSON-safe dict, plus financial inputs."""
    fin = _fin(bid)
    ev = cm.evaluate_covenants(fin, _rules(bid), AS_OF, _aml(bid))
    out = cm.to_jsonable(ev)
    out["financials"] = cm.to_jsonable({k: fin[k] for k in fin if k.endswith("_m")})
    return out


def stress_borrower(bid: str, ebitda_shock_pct: float, rate_shock_bps: int) -> dict:
    if not -50 <= float(ebitda_shock_pct) <= 50:
        raise ValueError("ebitda_shock_pct must be between -50 and +50.")
    if not -500 <= int(rate_shock_bps) <= 500:
        raise ValueError("rate_shock_bps must be between -500 and +500.")
    return cm.to_jsonable(cm.stress_test(_fin(bid), _rules(bid), float(ebitda_shock_pct), int(rate_shock_bps),
                                         AS_OF, _aml(bid)))


def _guarded(user: Any, action: str, bid: str) -> dict:
    try:
        return assert_borrower_access(user, bid)
    except NotFoundAntiOracle:
        db.audit(user, action + ".DENIED", str(bid), {"reason": "not_found_or_not_entitled"})
        raise


# ------------------------------------------------------------------ public tools
def search_credit_policies(user: Any, query: str, doc_type: str | None = None, top_k: int = 5,
                           mode: str = "hybrid_rerank", trace_id: str | None = None) -> dict:
    from backend.app.rag.retriever import get_retriever

    top_k = max(1, min(int(top_k or 5), 20))
    r = get_retriever()
    scope = scope_desks(user)
    hits = r.search(query, scope, mode=mode, top_k=top_k, doc_type=doc_type)
    results = [Citation.from_hit(i, h).model_dump() for i, h in enumerate(hits, 1)]
    debug = {"mode": mode, "scope_desks": scope, "reranker": r.reranker_name, "embedding_backend": r.embedding_backend,
             "hits": [h.public() for h in hits]}
    db.audit(user, "search_credit_policies", scrub_for_egress(query[:200]), {"doc_type": doc_type, "top_k": top_k, "mode": mode,
                                                           "results": [c["doc_id"] for c in results]}, trace_id)
    return {"results": results, "debug": debug}


def get_borrower_covenant_status(user: Any, borrower_id: str, trace_id: str | None = None) -> dict:
    bid = str(borrower_id or "").upper().strip()
    master = _guarded(user, "get_borrower_covenant_status", bid)
    gold = _gold(bid) or {}
    ev = evaluate_borrower(bid)
    rules = cm.to_jsonable(_rules(bid))
    db.audit(user, "get_borrower_covenant_status", bid, {"status": ev["status"]}, trace_id)
    return {**gold, "borrower_id": bid, "legal_name": master.get("legal_name"), "desk_code": master.get("desk_code"),
            "facility_name": master.get("facility_name"), "smbc_role": master.get("smbc_role"),
            "status": ev["status"], "evaluation": ev, "covenant_rules": rules}


def run_covenant_stress_test(user: Any, borrower_id: str, ebitda_shock_pct: float, rate_shock_bps: int,
                             trace_id: str | None = None) -> dict:
    bid = str(borrower_id or "").upper().strip()
    master = _guarded(user, "run_covenant_stress_test", bid)
    res = stress_borrower(bid, ebitda_shock_pct, rate_shock_bps)
    db.audit(user, "run_covenant_stress_test", bid, {"ebitda_shock_pct": ebitda_shock_pct,
                                                     "rate_shock_bps": rate_shock_bps,
                                                     "new_breaches": res.get("new_breaches")}, trace_id)
    return {"borrower_id": bid, "legal_name": master.get("legal_name"), **res}


def draft_credit_memo_section(user: Any, borrower_id: str, section: str = "full", trace_id: str | None = None,
                              thread_id: str | None = None) -> dict:
    bid = str(borrower_id or "").upper().strip()
    master = _guarded(user, "draft_credit_memo_section", bid)
    section = section if section in MEMO_SECTIONS else "full"
    ev = evaluate_borrower(bid)
    cites = search_credit_policies(user, f"{master.get('legal_name')} financial covenant breach equity cure waiver",
                                   top_k=4, trace_id=trace_id)["results"]
    stress = stress_borrower(bid, -10, 100) if section in ("full", "stress_test") else None
    md = build_memo({**master}, ev, cites, stress, getattr(user, "name", ""), section)
    approval_id = "APR-" + uuid.uuid4().hex[:10]
    db.insert_hitl(approval_id, thread_id or f"mcp-{uuid.uuid4().hex[:8]}", bid,
                   f"{master.get('legal_name')} - {ev['status']} - memo section '{section}'", md, _uid(user))
    aid = db.audit(user, "draft_credit_memo_section", bid, {"section": section, "approval_id": approval_id,
                                                            "status": "PENDING_HITL_APPROVAL"}, trace_id)
    return {"status": "PENDING_HITL_APPROVAL", "markdown": md, "audit_id": aid, "approval_id": approval_id,
            "borrower_id": bid, "section": section}


def list_borrowers(user: Any, trace_id: str | None = None) -> list[dict]:
    scope = set(scope_desks(user))
    rows = []
    master = lh.borrower_master()
    for r in lh.read_rows("gold", "gold_borrower_covenant_status"):
        if r.get("desk_code") in scope:
            r = dict(r)
            if isinstance(r.get("checks_json"), str):
                try:
                    r["checks"] = json.loads(r.pop("checks_json"))
                except Exception:
                    pass
            m = master.get(r["borrower_id"], {})
            r.update({"facility_name": m.get("facility_name"), "smbc_role": m.get("smbc_role"),
                      "internal_rating": m.get("internal_rating")})
            rows.append(cm.to_jsonable(r))
    db.audit(user, "list_borrowers", "*", {"count": len(rows)}, trace_id)
    return rows[:ROW_CAP]
