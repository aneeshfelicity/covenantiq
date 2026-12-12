"""SMBC CovenantIQ governed MCP server.

Every tool delegates to backend.app.tools.governed (same RLS, audit and anti-oracle behaviour as REST and agents).
Identity: `token` argument -> env COVENANTIQ_TOKEN -> env COVENANTIQ_PERSONA (default 'maya').
The persona fallback is only for a local single-user process (--stdio / in-process); HTTP mode requires a token.
"""
from __future__ import annotations

import argparse
import os
from typing import Annotated, Any

from fastmcp import FastMCP
from pydantic import Field

from backend.app.config import settings

mcp = FastMCP("SMBC CovenantIQ Governed Credit Tools")

NOT_FOUND_MSG = "Resource not found or not accessible."
_HTTP_MODE = False  # set by main() for the network transport


def _resolve_user(token: str | None = None):
    """Resolve caller identity. Invalid/unknown identity -> PermissionError (no access by default)."""
    from backend.app.security import auth

    tok = token or os.environ.get("COVENANTIQ_TOKEN")
    if tok:
        try:
            return auth.decode_token(tok)
        except Exception as exc:
            raise PermissionError("Invalid or expired token.") from exc
    if _HTTP_MODE:  # never let an unauthenticated network caller borrow a persona
        raise PermissionError("Invalid or expired token.")
    pid = os.environ.get("COVENANTIQ_PERSONA", "maya")
    from evals._common import user_for_persona

    try:
        return user_for_persona(pid)
    except KeyError as exc:
        raise PermissionError(f"Unknown persona '{pid}'.") from exc


def _guard(fn, *args, **kwargs) -> dict[str, Any]:
    from backend.app.security.rls import NotFoundAntiOracle

    try:
        return fn(*args, **kwargs)
    except NotFoundAntiOracle:
        return {"error": "not_found", "message": NOT_FOUND_MSG}


@mcp.tool
def search_credit_policies(
    query: Annotated[str, Field(description="Natural-language question about policies, credit agreements or filings.")],
    doc_type: Annotated[str | None, Field(description="Optional filter: CREDIT_AGREEMENT, BORROWER_FILING or POLICY.")] = None,
    top_k: Annotated[int, Field(ge=1, le=20, description="Number of cited passages to return.")] = 5,
    token: Annotated[str | None, Field(description="Optional CovenantIQ JWT; defaults to env identity.")] = None,
) -> dict:
    """Hybrid (dense + BM25 + RRF + rerank) search over credit policies, credit agreements and filings.

    Results are row-level-secured to the caller's desks (plus GLOBAL_POLICY) and every passage carries a citation
    (doc_id, section_path, page). Passages with detected prompt-injection are sanitised upstream.
    """
    from backend.app.tools import governed

    return _guard(governed.search_credit_policies, _resolve_user(token), query, doc_type, top_k)


@mcp.tool
def get_borrower_covenant_status(
    borrower_id: Annotated[str, Field(description="Borrower id, e.g. BRW-001.")],
    token: Annotated[str | None, Field(description="Optional CovenantIQ JWT; defaults to env identity.")] = None,
) -> dict:
    """Deterministic covenant status for a borrower: ratios, thresholds, headroom, equity cure, status flag
    (COMPLIANT / WATCHLIST_STEPDOWN / ACTIVE_BREACH / AML_EDD_HOLD) and the covenant rule list.

    Missing and unauthorised borrowers return an identical not-found message (anti-oracle).
    """
    from backend.app.tools import governed

    return _guard(governed.get_borrower_covenant_status, _resolve_user(token), borrower_id)


@mcp.tool
def run_covenant_stress_test(
    borrower_id: Annotated[str, Field(description="Borrower id, e.g. BRW-001.")],
    ebitda_shock_pct: Annotated[float, Field(ge=-50, le=50, description="EBITDA shock in percent, -50..50.")],
    rate_shock_bps: Annotated[int, Field(ge=-500, le=500, description="Rate shock on floating debt in bps, -500..500.")],
    token: Annotated[str | None, Field(description="Optional CovenantIQ JWT; defaults to env identity.")] = None,
) -> dict:
    """Pro-forma covenant stress test. EBITDA' = EBITDA*(1+pct/100); interest' = interest + floating debt*bps/10000.
    Returns stressed net leverage, interest coverage, DSCR, liquidity and any new breaches. Math is deterministic.
    """
    from backend.app.tools import governed

    return _guard(governed.run_covenant_stress_test, _resolve_user(token), borrower_id, ebitda_shock_pct, rate_shock_bps)


@mcp.tool
def draft_credit_memo_section(
    borrower_id: Annotated[str, Field(description="Borrower id, e.g. BRW-001.")],
    section: Annotated[str, Field(description="Memo section, e.g. 'covenant_waiver', 'risk_summary'.")],
    token: Annotated[str | None, Field(description="Optional CovenantIQ JWT; defaults to env identity.")] = None,
) -> dict:
    """Draft a credit memo section. The draft is NEVER final: status is PENDING_HITL_APPROVAL and a Credit Committee
    approver must release it through the human-in-the-loop queue. Returns markdown and an audit id."""
    from backend.app.tools import governed

    return _guard(governed.draft_credit_memo_section, _resolve_user(token), borrower_id, section)


def main() -> None:
    ap = argparse.ArgumentParser(description="SMBC CovenantIQ MCP server")
    ap.add_argument("--stdio", action="store_true", help="Run over stdio (Claude Desktop / VS Code).")
    ap.add_argument("--port", type=int, default=getattr(settings, "mcp_port", 8001))
    args = ap.parse_args()
    global _HTTP_MODE
    _HTTP_MODE = not args.stdio
    if args.stdio:
        mcp.run(transport="stdio")
    else:
        mcp.run(transport="http", host="127.0.0.1", port=args.port, path="/mcp")


if __name__ == "__main__":
    main()
