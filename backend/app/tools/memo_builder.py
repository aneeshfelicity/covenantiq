"""Credit Committee waiver / escalation memo builder (deterministic Markdown from covenant math + citations)."""
from __future__ import annotations

from datetime import date
from typing import Any

METRIC_LABEL = {"net_leverage": "Net Leverage Ratio", "interest_coverage": "Interest Coverage Ratio",
                "liquidity": "Minimum Liquidity", "dscr": "Debt Service Coverage Ratio"}


def fmt_metric(metric: str, v: Any) -> str:
    if v is None:
        return "n/a"
    v = float(v)
    return f"${v:,.2f}M" if metric == "liquidity" else f"{v:.2f}x"


def fmt_headroom(metric: str, v: Any) -> str:
    v = float(v)
    sign = "+" if v >= 0 else "-"
    return f"{sign}${abs(v):,.2f}M" if metric == "liquidity" else f"{sign}{abs(v):.2f}x"


def _cite_for(citations: list[dict], *needles: str) -> str:
    for c in citations or []:
        blob = f"{c.get('doc_id', '')} {c.get('section_path', '')} {c.get('snippet', '')}"
        if all(n.lower() in blob.lower() for n in needles):
            return f" [{c['n']}]"
    return ""


def build_memo(borrower: dict, evaluation: dict, citations: list[dict] | None = None, stress: dict | None = None,
               requested_by: str = "", section: str = "full") -> str:
    """borrower: master/gold row; evaluation: to_jsonable(evaluate_covenants(...)) (+ optional 'financials')."""
    citations = citations or []
    bid = borrower.get("borrower_id", "")
    name = borrower.get("legal_name", bid)
    status = evaluation.get("status", "UNKNOWN")
    ratios = evaluation.get("ratios", {})
    cure = float(evaluation.get("equity_cure_required") or 0)
    fails = [c for c in evaluation.get("checks", []) if not c.get("passed")]
    kind = "Covenant Waiver / Equity Cure Escalation" if status == "ACTIVE_BREACH" else (
        "AML Enhanced Due Diligence Escalation" if status == "AML_EDD_HOLD" else "Covenant Monitoring Memo")
    lines = [
        f"# Credit Committee Memo - {kind}",
        "",
        f"**Borrower:** {name} ({bid})  ",
        f"**Desk:** {borrower.get('desk_code', '')}  |  **Facility:** {borrower.get('facility_name', borrower.get('facility', ''))}  ",
        f"**Test date:** Q3 FY2026 ({evaluation.get('as_of', '2026-09-30')})  |  **Prepared:** {date.today().isoformat()}"
        + (f" by {requested_by}" if requested_by else "") + "  ",
        f"**Covenant status:** `{status}`  |  **Decision required:** Credit Committee (HITL)  ",
        "",
        "> DRAFT - PENDING_HITL_APPROVAL. Prepared by CovenantIQ from deterministic covenant math (Decimal, "
        "ROUND_HALF_UP). Synthetic data; not a credit decision.",
        "",
    ]
    if section in ("full", "summary", "executive_summary"):
        lines += ["## 1. Executive Summary", ""]
        if status == "ACTIVE_BREACH":
            for c in fails:
                lines.append(f"- **{METRIC_LABEL.get(c['metric'], c['metric'])}** of {fmt_metric(c['metric'], c['actual'])} "
                             f"breaches the {c['operator']} {fmt_metric(c['metric'], c['threshold'])} covenant under "
                             f"{c.get('clause_ref', '')} (headroom {fmt_headroom(c['metric'], c['headroom'])})"
                             f"{_cite_for(citations, bid, c.get('clause_ref', '')[-4:-3] or '')}.")
            if cure > 0:
                lines.append(f"- An **equity cure of ${cure:,.2f}M** would restore compliance (Net Debt − cap × EBITDA)"
                             f"{_cite_for(citations, 'cure')}; the cure right must be exercised within the contractual "
                             f"cure period.")
        elif status == "AML_EDD_HOLD":
            lines.append("- Financial covenants are met, but a sanctions/watchlist exposure triggers an AML Enhanced Due "
                         f"Diligence hold under policy{_cite_for(citations, 'POL-003')}.")
        else:
            lines.append(f"- All tested covenants are currently met; status `{status}`.")
        lines.append("")
    if section in ("full", "covenants", "covenant_analysis"):
        lines += ["## 2. Covenant Compliance (Q3 FY2026)", "",
                  "| Covenant | Clause | Requirement | Actual | Headroom | Result |", "|---|---|---|---|---|---|"]
        for c in evaluation.get("checks", []):
            m = c["metric"]
            lines.append(f"| {METRIC_LABEL.get(m, m)} | {c.get('clause_ref', '')} | {c['operator']} {fmt_metric(m, c['threshold'])} | "
                         f"{fmt_metric(m, c['actual'])} | {fmt_headroom(m, c['headroom'])} | {'PASS' if c['passed'] else '**BREACH**'} |")
        nd = ratios.get("net_debt")
        lines += ["", f"Net Debt ${float(nd):,.2f}M; DSCR {fmt_metric('dscr', ratios.get('dscr'))}." if nd is not None else "", ""]
        nxt = evaluation.get("next_stepdown")
        if nxt:
            lines += [f"Scheduled step-down to {float(nxt['cap']):.2f}x on {nxt['date']} ({nxt.get('clause_ref', '')}): projected "
                      f"headroom {fmt_headroom('net_leverage', nxt['projected_headroom'])}"
                      f"{' - projected breach' if nxt.get('projected_breach') else ''}.", ""]
    if stress and section in ("full", "stress", "stress_test"):
        inp, after = stress.get("inputs", {}), stress.get("after", {})
        ar = after.get("ratios", {})
        lines += ["## 3. Stress Test", "",
                  f"EBITDA shock {inp.get('ebitda_shock_pct')}% / rate shock +{inp.get('rate_shock_bps')}bps: EBITDA "
                  f"${float(inp.get('ebitda_after', 0)):,.2f}M, cash interest ${float(inp.get('cash_interest_after', 0)):,.2f}M, "
                  f"Net Leverage {fmt_metric('net_leverage', ar.get('net_leverage'))}, Interest Coverage "
                  f"{fmt_metric('interest_coverage', ar.get('interest_coverage'))}. New breaches: "
                  f"{', '.join(stress.get('new_breaches') or []) or 'none'}.", ""]
    if section in ("full", "recommendation"):
        lines += ["## 4. Recommendation & Required Actions", ""]
        if status == "ACTIVE_BREACH":
            lines += ["1. Notify the Borrower and syndicate of the financial covenant Event of Default trigger; reserve all rights.",
                      f"2. Require equity cure of **${cure:,.2f}M** within the cure period, or present a waiver/amendment "
                      "for Credit Committee consideration (fee + tighter reporting).",
                      "3. Move the credit to Watchlist; refresh internal risk rating and allowance per credit policy"
                      f"{_cite_for(citations, 'POL-001')}.",
                      "4. No waiver may be granted without Credit Committee approval (human-in-the-loop)."]
        elif status == "AML_EDD_HOLD":
            lines += ["1. Place new drawings on hold pending AML Enhanced Due Diligence.",
                      "2. Escalate to BSA/AML Compliance; document screening results and remediation plan."]
        else:
            lines += ["1. Continue standard quarterly monitoring."]
        lines.append("")
    if citations:
        lines += ["## Sources", ""] + [f"[{c['n']}] {c['doc_id']} - {c.get('section_path', '')}" for c in citations] + [""]
    lines += ["---", "**Approval:** PENDING - requires CREDIT_COMMITTEE_APPROVER sign-off."]
    return "\n".join(x for x in lines if x is not None)
