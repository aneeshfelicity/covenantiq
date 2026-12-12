"""MCP tool catalogue + REST execution bridge (same governed.py layer as the FastMCP server)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.app.db import sqlite as db
from backend.app.security.auth import UserContext
from backend.app.security.rate_limit import rate_limited_user
from backend.app.security.rls import ANTI_ORACLE_HTTP, NotFoundAntiOracle
from backend.app.tools import governed

router = APIRouter(prefix="/mcp", tags=["mcp"])

TOOLS = [
    {"name": "search_credit_policies",
     "description": "Hybrid (dense+BM25+rerank) search over credit policies and agreements, pre-filtered to the "
                    "caller's desk entitlements. Returns citations.",
     "input_schema": {"type": "object", "properties": {
         "query": {"type": "string"},
         "doc_type": {"type": ["string", "null"], "enum": ["CREDIT_AGREEMENT", "BORROWER_FILING", "POLICY", None]},
         "top_k": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5}}, "required": ["query"]}},
    {"name": "get_borrower_covenant_status",
     "description": "Deterministic Q3 FY2026 covenant status (ratios, thresholds, headroom, equity cure) for one "
                    "borrower. Returns not-found for missing or unauthorized borrowers (anti-oracle).",
     "input_schema": {"type": "object", "properties": {"borrower_id": {"type": "string", "pattern": "^BRW-\\d{3}$"}},
                      "required": ["borrower_id"]}},
    {"name": "run_covenant_stress_test",
     "description": "Re-runs covenant math under an EBITDA shock (±50%) and floating-rate shock (±500bps).",
     "input_schema": {"type": "object", "properties": {
         "borrower_id": {"type": "string"},
         "ebitda_shock_pct": {"type": "number", "minimum": -50, "maximum": 50},
         "rate_shock_bps": {"type": "integer", "minimum": -500, "maximum": 500}},
         "required": ["borrower_id", "ebitda_shock_pct", "rate_shock_bps"]}},
    {"name": "draft_credit_memo_section",
     "description": "Drafts a Credit Committee memo section; always returns PENDING_HITL_APPROVAL (never self-approves).",
     "input_schema": {"type": "object", "properties": {
         "borrower_id": {"type": "string"},
         "section": {"type": "string", "enum": list(governed.MEMO_SECTIONS), "default": "full"}},
         "required": ["borrower_id"]}},
]
_DISPATCH = {
    "search_credit_policies": lambda u, a: governed.search_credit_policies(
        u, a["query"], a.get("doc_type"), int(a.get("top_k", 5))),
    "get_borrower_covenant_status": lambda u, a: governed.get_borrower_covenant_status(u, a["borrower_id"]),
    "run_covenant_stress_test": lambda u, a: governed.run_covenant_stress_test(
        u, a["borrower_id"], float(a["ebitda_shock_pct"]), int(a["rate_shock_bps"])),
    "draft_credit_memo_section": lambda u, a: governed.draft_credit_memo_section(
        u, a["borrower_id"], a.get("section", "full")),
    "list_borrowers": lambda u, a: governed.list_borrowers(u),
}


class ExecuteBody(BaseModel):
    tool: str
    args: dict = {}


@router.get("/tools")
def tools() -> list[dict]:
    return TOOLS


@router.post("/execute")
def execute(body: ExecuteBody, user: UserContext = Depends(rate_limited_user)) -> dict:
    fn = _DISPATCH.get(body.tool)
    if fn is None:
        raise HTTPException(404, f"Unknown tool '{body.tool}'.")
    db.audit(user, "mcp.execute", body.tool, {"args": body.args, "via": "rest"})
    try:
        return {"result": fn(user, body.args or {}), "tool": body.tool, "executed_as": user.persona_id or user.user_id}
    except NotFoundAntiOracle:
        raise HTTPException(404, ANTI_ORACLE_HTTP)
    except KeyError as e:
        raise HTTPException(422, f"Missing argument: {e}")
    except ValueError as e:
        raise HTTPException(422, str(e))
