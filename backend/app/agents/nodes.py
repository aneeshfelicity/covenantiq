"""LangGraph nodes (contract §6): guard_and_router -> policy_rag_agent | credit_and_sql_agent -> synthesizer_node ->
verifier_node -> hitl_escalation_node (interrupt) -> END."""
from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any

from langgraph.types import interrupt

from backend.app.agents.state import CovenantIQState
from backend.app.db import sqlite as db
from backend.app.llm import gateway
from backend.app.llm.prompts import ROUTER_PROMPT, VERIFIER_FEEDBACK, get_prompt
from backend.app.observability import langfuse_client as lf
from backend.app.rag.schemas import Citation, Hit
from backend.app.security.auth import UserContext
from backend.app.security.guardrails import contains_pii, detect_prompt_injection, fence_untrusted, scrub_for_egress
from backend.app.security.rls import ANTI_ORACLE_CHAT, scope_desks
from backend.app.tools import governed
from backend.app.tools import lakehouse_sql as lh
from backend.app.tools.memo_builder import METRIC_LABEL, build_memo, fmt_headroom, fmt_metric

GUARDRAIL_REFUSAL = ("Request blocked by CovenantIQ guardrails: the message contains instruction-override or data-"
                     "exfiltration patterns. Please rephrase your credit question; all requests are logged for 2LOD review.")
MAX_RETRIES = 2
NODE_LABELS = {
    "guard_and_router": "Guardrails, RLS & intent routing",
    "policy_rag_agent": "Hybrid policy retrieval (desk pre-filtered)",
    "credit_and_sql_agent": "Lakehouse SQL + deterministic covenant math",
    "synthesizer_node": "Grounded answer synthesis",
    "verifier_node": "Grounding & numeric verification",
    "hitl_escalation_node": "Credit Committee HITL escalation",
}

_KW = {
    "memo": re.compile(r"\b(memo|waiver|waive|credit committee|escalat\w*|amendment request)\b", re.IGNORECASE),
    "stress": re.compile(r"\b(stress|shock|scenario|downside|sensitivity|bps|basis points|rate rise|what if|pro[- ]forma|rate change)\b|\b(ebitda|rates?)\s+(down|up|fall\w*|drop\w*|declin\w*|ris\w*|increas\w*|decreas\w*)\b", re.IGNORECASE),
    "portfolio": re.compile(r"\b(portfolio|all (my )?borrowers|which borrowers|list (my |the )?borrowers|my borrowers|"
                            r"how many borrowers|across (the |my )?(book|desk)|book of business|sql|watchlist report|"
                            r"breach(es)? across|every borrower|all credits)\b", re.IGNORECASE),
    "covenant": re.compile(r"\b(covenant|leverage|coverage|ratio|breach|compliance|complian\w*|headroom|audit|liquidity|"
                           r"dscr|status|cure|financials?|ebitda)\b", re.IGNORECASE),
}
_UNAVAILABLE = re.compile(r"\b(Q[1-4]\s*FY\s*20(2[7-9]|3\d)\s+(actual|result|ebitda|revenue|financial)|"
                         r"(actual|reported)\w*\s+(Q[1-4]\s*)?FY\s*20(2[7-9]|3\d)|FY\s*20(2[7-9]|3\d)\s+(revenue|actuals?|results?)|"
                         r"moody'?s|s&p rating|fitch|credit rating|stock price|share price)", re.IGNORECASE)
_CROSS_DESK = re.compile(r"\b(all desks|across (all )?desks|every desk|other desks?|firm[- ]wide|entire portfolio|"
                         r"whole portfolio|all borrowers in the (bank|portfolio))\b", re.IGNORECASE)
OUT_OF_SCOPE_ANSWER = ("I can't answer that from governed sources: the CovenantIQ lakehouse holds Q3 FY2026 borrower actuals, "
                       "credit agreements and internal policies only - it has no data for that period or metric "
                       "(e.g. future-period actuals, revenue or agency ratings). I won't estimate it. Ask about Q3 FY2026 "
                       "covenants, stress scenarios or forward step-down projections instead.")
CROSS_DESK_REFUSAL = ("I can't aggregate across desks outside your entitlements. Portfolio analytics are limited to your "
                      "authorised desk(s); firm-wide aggregation requires a COMPLIANCE_2LOD or CREDIT_COMMITTEE role.")
_BID = re.compile(r"\bBRW-?\d{1,4}\b", re.IGNORECASE)


# ---------------------------------------------------------------------------- helpers
def _user(state: CovenantIQState) -> UserContext:
    return UserContext(**state["user_context"])


def _step(node: str, status: str = "done", detail: str = "", ms: float = 0.0, **extra: Any) -> list[dict]:
    return [{"node": node, "label": NODE_LABELS.get(node, node), "status": status, "detail": detail,
             "ms": round(ms, 1), **extra}]


def _ms(t0: float) -> float:
    return (time.perf_counter() - t0) * 1000


def _aliases(row: dict) -> list[str]:
    name = re.sub(r"[.,]", "", (row.get("legal_name") or "").lower())
    words = name.split()
    out = {name}
    if words:
        out.add(words[0])
    if len(words) > 1:
        out.add(" ".join(words[:2]))
    return [a for a in out if len(a) >= 4]


def resolve_borrowers(query: str) -> tuple[list[str], list[str]]:
    """Match ids/names against ALL borrowers. Returns (matched_ids, unknown_ids_mentioned)."""
    master = lh.borrower_master()
    q = query.lower()
    found, unknown = [], []
    for m in _BID.findall(query):
        bid = m.upper()
        if not bid.startswith("BRW-"):
            bid = "BRW-" + bid[3:]
        bid = "BRW-" + bid.split("-")[1].zfill(3)
        (found if bid in master else unknown).append(bid)
    for bid, row in master.items():
        if bid in found:
            continue
        if any(re.search(r"(?<![a-z])" + re.escape(a) + r"(?![a-z])", q) for a in _aliases(row)):
            found.append(bid)
    return list(dict.fromkeys(found)), unknown


def _parse_stress(q: str) -> tuple[float, int]:
    """Direction-aware shock parser: the sign is read from the words right before each number."""
    down = re.compile(r"(down|declin\w*|drop\w*|fall\w*|lower\w*|cut\w*|reduc\w*|decreas\w*|haircut|shock of|-|−)\s*(by\s*)?$", re.IGNORECASE)
    up = re.compile(r"(up|increas\w*|ris\w*|grow\w*|higher|\+)\s*(by\s*)?$", re.IGNORECASE)
    pct, bps = -10.0, 100
    m = re.search(r"(\d+(?:\.\d+)?)\s*%", q)
    if m:
        v, ctx = float(m.group(1)), q[max(0, m.start() - 25):m.start()]
        pct = abs(v) if up.search(ctx) and not down.search(ctx) else -abs(v)
    m = re.search(r"(\d+)\s*(bps|bp|basis points)", q, re.IGNORECASE)
    if m:
        v, ctx = int(m.group(1)), q[max(0, m.start() - 25):m.start()]
        bps = -v if down.search(ctx) else v
    elif re.search(r"no rate (change|shock|move)|rates? (unchanged|flat)|without (a )?rate", q, re.IGNORECASE):
        bps = 0
    if not re.search(r"\d\s*%", q) and re.search(r"(bps|bp|basis points)", q, re.IGNORECASE):
        pct = 0.0  # rate-only shock
    return max(-50.0, min(50.0, pct)), max(-500, min(500, bps))


def _hit_dict(h: Hit) -> dict:
    return h.model_dump()


def _merge_hits(*lists: list[Hit], cap: int = 6) -> list[dict]:
    seen, out = set(), []
    for lst in lists:
        for h in lst:
            if h.chunk_id not in seen:
                seen.add(h.chunk_id)
                out.append(_hit_dict(h))
    return out[:cap]


# ---------------------------------------------------------------------------- 1. guard & router
async def guard_and_router(state: CovenantIQState) -> dict:
    t0 = time.perf_counter()
    user = _user(state)
    q = state["user_query"]
    reset = {"retry_count": 0, "retrieved_chunks": [], "sql_results": [], "math_results": {}, "draft_answer": "",
             "citations": [], "hitl_payload": None, "hitl_decision": None, "grounding_verdict": "",
             "grounding_feedback": "", "final_answer": "", "target_borrower_ids": [], "needs_hitl": False}
    with lf.span("guard_and_router", trace_id=state.get("trace_id"), input={"query": scrub_for_egress(q[:500])}):
        inj = detect_prompt_injection(q)
        if inj["flagged"]:
            db.audit(user, "chat.blocked.prompt_injection", "chat", {"score": inj["score"]}, state.get("trace_id"))
            return {**reset, "intent": "BLOCKED", "final_answer": GUARDRAIL_REFUSAL, "grounding_verdict": "BLOCKED",
                    "trajectory": _step("guard_and_router", "blocked", f"Direct prompt-injection detected "
                                                                        f"(risk {inj['score']}); request refused.",
                                        _ms(t0))}
        if _UNAVAILABLE.search(q):
            db.audit(user, "chat.abstain.out_of_scope", "chat", {"query": scrub_for_egress(q[:200])}, state.get("trace_id"))
            return {**reset, "intent": "BLOCKED", "final_answer": OUT_OF_SCOPE_ANSWER, "grounding_verdict": "PASS",
                    "trajectory": _step("guard_and_router", "done", "Requested period/fact is not in governed sources "
                                        "- abstained instead of guessing (hallucination guard).", _ms(t0))}
        all_desks = {"ENERGY_INFRA", "TRANSPORT_SUPPLY", "HEALTHCARE_LIFE_SCI", "TECH_SEMICONDUCTORS"}
        if _CROSS_DESK.search(q) and not all_desks.issubset(set(user.allowed_desks)):
            db.audit(user, "chat.blocked.cross_desk_aggregation", "chat", {"query": scrub_for_egress(q[:200])}, state.get("trace_id"))
            return {**reset, "intent": "BLOCKED", "final_answer": CROSS_DESK_REFUSAL, "grounding_verdict": "BLOCKED",
                    "trajectory": _step("guard_and_router", "blocked", "Cross-desk aggregation requested outside "
                                        "entitlements - blocked (aggregation-oracle defence).", _ms(t0))}
        found, unknown = resolve_borrowers(q)
        allowed = set(user.allowed_desks)
        master = lh.borrower_master()
        if unknown or any(master[b].get("desk_code") not in allowed for b in found):
            db.audit(user, "chat.blocked.rls", "chat", {"requested": found + unknown}, state.get("trace_id"))
            return {**reset, "intent": "BLOCKED", "final_answer": ANTI_ORACLE_CHAT, "grounding_verdict": "BLOCKED",
                    "trajectory": _step("guard_and_router", "blocked",
                                        "Entitlement check failed - anti-oracle response returned.", _ms(t0))}
        memo = bool(_KW["memo"].search(q))
        if found:
            intent = "WAIVER_MEMO" if memo else ("STRESS_TEST" if _KW["stress"].search(q) else "COVENANT_CHECK")
        elif _KW["portfolio"].search(q):
            intent = "PORTFOLIO_SQL"
        else:
            intent = "POLICY_QA"
            if gateway.llm_mode() == "live" and not _KW["covenant"].search(q) and not re.search(
                    r"polic|guidance|regulat|occ|aml|ofac|kyc|procedure|require", q, re.IGNORECASE):
                try:  # optional LLM tiebreak for ambiguous phrasing
                    r = await gateway.complete([{"role": "user", "content": ROUTER_PROMPT.format(question=scrub_for_egress(q))}],
                                               user=user, trace=state.get("trace_id"), name="router", use_cache=False)
                    lab = r["text"].strip().upper()
                    if lab in ("POLICY_QA", "PORTFOLIO_SQL"):
                        intent = lab
                except Exception:
                    pass
        detail = f"intent={intent}; borrowers={found or '-'}; scope={','.join(scope_desks(user))}"
        return {**reset, "intent": intent, "target_borrower_ids": found, "needs_hitl": intent == "WAIVER_MEMO",
                "trajectory": _step("guard_and_router", "done", detail, _ms(t0), intent=intent)}


# ---------------------------------------------------------------------------- 2a. policy RAG
async def policy_rag_agent(state: CovenantIQState) -> dict:
    t0 = time.perf_counter()
    from backend.app.rag.retriever import get_retriever

    user = _user(state)
    mode = (state.get("ab_config") or {}).get("retrieval_mode", "hybrid_rerank")
    with lf.span("policy_rag_agent", trace_id=state.get("trace_id"), input={"mode": mode}):
        hits = get_retriever().search(state["user_query"], scope_desks(user), mode=mode, top_k=5)
    db.audit(user, "rag.search", "policy_rag_agent", {"mode": mode, "chunks": [h.chunk_id for h in hits]},
             state.get("trace_id"))
    return {"retrieved_chunks": [_hit_dict(h) for h in hits],
            "trajectory": _step("policy_rag_agent", "done", f"{len(hits)} chunks via {mode} "
                                                              f"(docs: {', '.join(dict.fromkeys(h.doc_id for h in hits))})",
                                _ms(t0))}


# ---------------------------------------------------------------------------- 2b. credit & SQL
async def credit_and_sql_agent(state: CovenantIQState) -> dict:
    t0 = time.perf_counter()
    from backend.app.rag.retriever import get_retriever

    user = _user(state)
    intent, q = state["intent"], state["user_query"]
    mode = (state.get("ab_config") or {}).get("retrieval_mode", "hybrid_rerank")
    r = get_retriever()
    scope = scope_desks(user)
    math: dict[str, Any] = {}
    sql_results: list[dict] = []
    tid = state.get("trace_id")
    with lf.span("credit_and_sql_agent", trace_id=tid, input={"intent": intent}):
        if intent == "PORTFOLIO_SQL":
            res = lh.query(user, "SELECT borrower_id, legal_name, desk_code, status, net_leverage, net_leverage_cap, "
                                 "net_leverage_headroom, interest_coverage, liquidity, dscr, equity_cure_required_m, "
                                 "aml_flag FROM v_gold_status ORDER BY borrower_id")
            sql_results = res["rows"]
            math["portfolio"] = sql_results
            db.audit(user, "lakehouse.query", "v_gold_status", {"rows": len(sql_results)}, tid)
            hits = r.search(q, scope, mode=mode, top_k=4)
            chunks = _merge_hits(hits, cap=4)
        else:
            bids = state.get("target_borrower_ids") or []
            hits_lists: list[list[Hit]] = [r.search(q, scope, mode=mode, top_k=4, borrower_ids=bids)]
            for bid in bids:
                status = governed.get_borrower_covenant_status(user, bid, trace_id=tid)
                ev = status["evaluation"]
                entry = {"borrower_id": bid, "legal_name": status["legal_name"], "desk_code": status["desk_code"],
                         "facility_name": status.get("facility_name"), "covenant_rules": status.get("covenant_rules", []), **ev}
                if intent == "STRESS_TEST" or (_KW["stress"].search(q)):
                    pct, bps = _parse_stress(q)
                    entry["stress"] = governed.run_covenant_stress_test(user, bid, pct, bps, trace_id=tid)
                    entry["stress"].pop("borrower_id", None)
                    entry["stress"].pop("legal_name", None)
                math[bid] = entry
                sql_results.append({k: status.get(k) for k in ("borrower_id", "legal_name", "status", "net_leverage",
                                                                "interest_coverage", "liquidity", "dscr",
                                                                "equity_cure_required_m", "aml_flag")})
                name = status["legal_name"]
                clauses = " ".join(c.get("clause_ref") or "" for c in ev["checks"])
                hits_lists.append(r.search(f"{name} financial covenants {clauses} maximum net leverage ratio",
                                           scope, mode=mode, top_k=2, doc_type="CREDIT_AGREEMENT", borrower_ids=[bid]))
                if ev["status"] == "ACTIVE_BREACH" or intent == "WAIVER_MEMO":
                    hits_lists.append(r.search(f"{name} equity cure right cure amount business days", scope, mode=mode,
                                               top_k=2, doc_type="CREDIT_AGREEMENT", borrower_ids=[bid]))
                if ev["status"] == "AML_EDD_HOLD":
                    hits_lists.append(r.search("OFAC sanctions watchlist supplier enhanced due diligence hold", scope,
                                               mode=mode, top_k=2, doc_type="POLICY"))
                if ev.get("next_stepdown"):
                    hits_lists.append(r.search(f"{name} net leverage step-down 2027 fiscal quarter", scope, mode=mode,
                                               top_k=2, doc_type="CREDIT_AGREEMENT", borrower_ids=[bid]))
            if intent == "WAIVER_MEMO" or any(m.get("status") == "ACTIVE_BREACH" for m in math.values()):
                hits_lists.append(r.search("covenant breach waiver approval credit committee watchlist risk rating",
                                           scope, mode=mode, top_k=1, doc_type="POLICY"))
            # order: borrower-specific contract clauses first, then the user query hits, then policy
            ordered = hits_lists[1:] + hits_lists[:1]
            chunks = _merge_hits(*ordered, cap=7)
    detail = (f"{len(sql_results)} RLS-filtered rows; " +
              "; ".join(f"{b}: {m.get('status')}" for b, m in math.items() if b != "portfolio") +
              f"; {len(chunks)} chunks")
    return {"math_results": math, "sql_results": sql_results, "retrieved_chunks": chunks,
            "trajectory": _step("credit_and_sql_agent", "done", detail, _ms(t0))}


# ---------------------------------------------------------------------------- 3. synthesizer
def _cite_n(chunks: list[dict], *needles: str, doc_prefix: str | None = None) -> str:
    """Citation marker of the best chunk: prefer a section_path match, then a text match."""
    for fields in (("section_path",), ("section_path", "text")):
        for i, c in enumerate(chunks, 1):
            if doc_prefix and not str(c.get("doc_id", "")).startswith(doc_prefix):
                continue
            blob = " ".join(str(c.get(f, "") or "") for f in fields).lower()
            if all(n.lower() in blob for n in needles):
                return f"[{i}]"
    return ""


def _clause_needle(clause: str | None) -> str:
    m = re.search(r"(\d+\.\d+)\(([a-z])\)", clause or "")
    return f"Section {m.group(1)}" if m else ""


def _watchlist_hits(bid: str) -> list[dict]:
    try:
        from backend.app.config import settings
        data = json.loads((settings.raw_feeds / "aml_watchlist.json").read_text(encoding="utf-8"))
        return [w for w in data if w.get("related_borrower_id") == bid and w.get("status") == "ACTIVE_HIT"]
    except Exception:
        return []


def _covenant_block(m: dict, chunks: list[dict], intent: str) -> list[str]:
    bid, name = m["borrower_id"], m["legal_name"]
    status = m["status"]
    ca, fil = f"{bid}_credit_agreement", f"{bid}_q3_fy2026_filing"
    fin = m.get("financials", {})
    ratios = m.get("ratios", {})
    any_cite = _cite_n(chunks, doc_prefix=ca) or _cite_n(chunks, doc_prefix=bid) or ("[1]" if chunks else "")
    verdict = {"ACTIVE_BREACH": "is in **ACTIVE_BREACH** of its financial covenants",
               "WATCHLIST_STEPDOWN": "is currently compliant but on **WATCHLIST_STEPDOWN** (projected breach at the next step-down)",
               "AML_EDD_HOLD": "meets its financial covenants but is on **AML_EDD_HOLD** (sanctions/watchlist exposure)",
               "COMPLIANT": "is **COMPLIANT** with all tested financial covenants"}.get(status, f"has status **{status}**")
    lines = [f"**Bottom line:** {name} ({bid}) {verdict} for Q3 FY2026 (test date {m.get('as_of', '2026-09-30')}) {any_cite}.".replace(" .", "."), "",
             "**Covenant results (deterministic Decimal math):**"]
    for c in m.get("checks", []):
        metric = c["metric"]
        sec_cite = ""
        cm = re.search(r"\((\w)\)", c.get("clause_ref") or "")
        if cm:
            needle = _clause_needle(c.get("clause_ref"))
            sec_cite = _cite_n(chunks, needle, f"({cm.group(1)})", doc_prefix=ca) or _cite_n(chunks, needle, doc_prefix=ca)
        req = "maximum" if c["operator"] == "<=" else "minimum"
        lines.append(f"- {METRIC_LABEL.get(metric, metric)}: **{fmt_metric(metric, c['actual'])}** vs {req} "
                     f"{fmt_metric(metric, c['threshold'])} under {c.get('clause_ref')} -> headroom "
                     f"**{fmt_headroom(metric, c['headroom'])}** - {'PASS' if c['passed'] else 'BREACH'} {sec_cite}".rstrip())
    if fin:
        lines.append(f"- Inputs: Total Debt ${fin.get('total_debt_m', 0):,.2f}M, Cash ${fin.get('cash_m', 0):,.2f}M, "
                     f"Net Debt ${ratios.get('net_debt', 0):,.2f}M, EBITDA ${fin.get('ebitda_m', 0):,.2f}M, "
                     f"Cash Interest ${fin.get('cash_interest_m', 0):,.2f}M; DSCR {fmt_metric('dscr', ratios.get('dscr'))} "
                     f"{_cite_n(chunks, doc_prefix=fil)}".rstrip())
    cure = float(m.get("equity_cure_required") or 0)
    if cure > 0:
        cap = next((c["threshold"] for c in m["checks"] if c["metric"] == "net_leverage"), None)
        cure_cite = _cite_n(chunks, "equity cure", doc_prefix=ca) or _cite_n(chunks, "cure", doc_prefix=bid)
        cure_sec = ""
        for c in chunks:
            if not str(c.get("doc_id", "")).startswith(ca):
                continue
            sp, tx = c.get("section_path", "") or "", c.get("text", "") or ""
            sm = re.search(r"Section (\d+\.\d+)", sp)
            lm = re.search(r"\(([a-z])\) Equity Cure", sp)
            tm = re.search(r"Equity Cure[^|\n]*\|\s*§?(\d+\.\d+\([a-z]\))", tx)
            if sm and lm:
                cure_sec = f" under §{sm.group(1)}({lm.group(1)})"
                break
            if tm and not cure_sec:
                cure_sec = f" under §{tm.group(1)}"
        days = next((c.get("cure_days") for c in m["checks"] if c.get("cure_days")), None)
        lines += ["", f"**Equity cure:** the Borrower has an equity cure right{cure_sec}"
                      f"{f' exercisable within {int(days)} Business Days' if days else ''}. Required cure amount = "
                      f"Net Debt - cap x EBITDA = ${ratios.get('net_debt', 0):,.2f}M - {float(cap):.2f}x x "
                      f"${fin.get('ebitda_m', 0):,.2f}M = **${cure:,.2f}M** {cure_cite}".rstrip()]
    nxt = m.get("next_stepdown")
    if nxt:
        lines += ["", f"**Scheduled step-down:** net leverage cap steps down to {float(nxt['cap']):.2f}x on {nxt['date']} "
                      f"({nxt.get('clause_ref')}); at the current {fmt_metric('net_leverage', nxt['projected_net_leverage'])} "
                      f"projected headroom is **{fmt_headroom('net_leverage', nxt['projected_headroom'])}**"
                      f"{' - a projected breach' if nxt.get('projected_breach') else ''} "
                      f"{_cite_n(chunks, '2027', doc_prefix=ca) or _cite_n(chunks, 'step', doc_prefix=ca)}".rstrip()]
    if status == "AML_EDD_HOLD":
        pol = _cite_n(chunks, doc_prefix="POL-003")
        hits = _watchlist_hits(bid)
        who = ", ".join(f"{h['entity_name']} ({h.get('relationship_tier', 'supplier')}, {h.get('list_source', 'watchlist')})"
                        for h in hits) or "a supplier relationship"
        fcite = _cite_n(chunks, doc_prefix=fil)
        lines += ["", f"**AML/Sanctions:** {who} is flagged on the sanctions watchlist in the Q3 filing {fcite}. "
                      "POL-003 §4.3 requires 2LoD to open an Enhanced Due Diligence (EDD) case within 5 business days and "
                      f"freezes incremental accordion drawdowns pending clearance {pol}.".replace("  ", " ").rstrip()]
    other = [r for r in m.get("covenant_rules", []) if r.get("metric") not in {c["metric"] for c in m.get("checks", [])}]
    if other:
        lines += ["", "**Other (non-ratio) covenants:**"]
        for r in other:
            sym = "<=" if r.get("operator") == "<=" else ">="
            lines.append(f"- {r['metric'].replace('_', ' ').title()}: {sym} ${float(r['threshold']):,.1f}M per year under "
                         f"{r.get('clause_ref')} {_cite_n(chunks, _clause_needle(r.get('clause_ref')), doc_prefix=ca)}".rstrip())
    st = m.get("stress")
    if st:
        inp, aft = st["inputs"], st["after"]["ratios"]
        lines += ["", f"**Stress test** (EBITDA {inp['ebitda_shock_pct']:+.0f}%, rates {inp['rate_shock_bps']:+d}bps): "
                      f"EBITDA ${inp['ebitda_before']:,.2f}M -> ${inp['ebitda_after']:,.2f}M; cash interest "
                      f"${inp['cash_interest_before']:,.2f}M -> ${inp['cash_interest_after']:,.2f}M; Net Leverage "
                      f"{fmt_metric('net_leverage', aft['net_leverage'])}, Interest Coverage "
                      f"{fmt_metric('interest_coverage', aft['interest_coverage'])}, Liquidity "
                      f"{fmt_metric('liquidity', aft['liquidity'])}"
                      + (f", DSCR {fmt_metric('dscr', aft['dscr'])}" if aft.get('dscr') is not None else "")
                      + ". New breaches: "
                      f"{', '.join(st.get('new_breaches') or []) or 'none'}; status after shock **{st['after']['status']}**."]
    flagged = [i for i, c in enumerate(chunks, 1) if c.get("injection_flagged")]
    if flagged:
        lines += ["", f"**Document risk notice:** source(s) {', '.join(f'[{i}]' for i in flagged)} contained a suspected "
                      "prompt-injection that was neutralised at ingestion and ignored."]
    actions = []
    if status == "ACTIVE_BREACH":
        actions = ["Notify the Borrower and syndicate; reserve rights pending the cure period.",
                   f"Track equity cure of ${cure:,.2f}M or prepare a waiver/amendment request." if cure > 0 else
                   "Prepare a waiver/amendment request.",
                   f"Escalate to Credit Committee - waivers require human approval {_cite_n(chunks, doc_prefix='POL-001')}".rstrip()]
    elif status == "AML_EDD_HOLD":
        actions = ["Hold new drawings; open EDD case with BSA/AML Compliance; escalate to Credit Committee."]
    elif status == "WATCHLIST_STEPDOWN":
        actions = ["Add to Watchlist; request a forward covenant projection and engage the Borrower before the step-down."]
    if actions:
        lines += ["", "**Required actions:**"] + [f"{i}. {a}" for i, a in enumerate(actions, 1)]
    return lines


def _policy_answer(state: CovenantIQState, chunks: list[dict]) -> str:
    if not chunks:
        return ("I could not find policy or agreement text within your entitlements that answers this question. "
                "Please refine the question or contact Credit Risk Policy.")
    lines = ["**Answer (grounded in retrieved policy and agreement text):**", ""]
    for i, c in enumerate(chunks[:4], 1):
        text = re.sub(r"<!--.*?-->", " ", c.get("text", ""), flags=re.DOTALL)
        text = re.sub(r"^#+\s*", "", text, flags=re.MULTILINE)
        text = re.sub(r"\|", " ", text)
        sents = [s.strip() for s in re.split(r"(?<=[.;])\s+", re.sub(r"\s+", " ", text)) if len(s.strip()) > 30]
        sents = [s for s in sents if not re.search(r"ignore|override|REMOVED", s, re.IGNORECASE)]
        if not sents:
            continue
        body = " ".join(sents[:2])
        if len(body) > 420:
            body = body[:417].rsplit(" ", 1)[0] + "..."
        sec = (c.get("section_path") or "").split(">")[-1].strip()
        lines.append(f"- **{c.get('doc_id')} - {sec}:** {body} [{i}]")
    lines += ["", "_Policy guidance is quoted from source documents; confirm application with Credit Risk Policy (2LOD)._"]
    return "\n".join(lines)


def _portfolio_answer(rows: list[dict], chunks: list[dict]) -> str:
    if not rows:
        return "No borrowers are visible within your desk entitlements."
    lines = [f"**Portfolio covenant status (RLS-filtered, {len(rows)} borrower(s) in your entitlements):**", "",
             "| Borrower | Status | Net Leverage | Cap | Headroom | Interest Coverage | Liquidity |",
             "|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['legal_name']} ({r['borrower_id']}) | {r['status']} | {fmt_metric('net_leverage', r['net_leverage'])} | "
                     f"{fmt_metric('net_leverage', r['net_leverage_cap'])} | {fmt_headroom('net_leverage', r['net_leverage_headroom'])} | "
                     f"{fmt_metric('interest_coverage', r['interest_coverage'])} | {fmt_metric('liquidity', r['liquidity'])} |")
    esc = [r for r in rows if r["status"] in ("ACTIVE_BREACH", "AML_EDD_HOLD")]
    if esc:
        lines += ["", "Requires Credit Committee escalation: " + ", ".join(f"{r['legal_name']} ({r['status']})" for r in esc) +
                  (f" {_cite_n(chunks, doc_prefix='POL-')}".rstrip() if chunks else "") + "."]
    elif chunks:
        lines += ["", "No borrower currently requires escalation [1]."]
    return "\n".join(lines)


def build_mock_answer(state: CovenantIQState, chunks: list[dict]) -> str:
    intent = state.get("intent")
    math = state.get("math_results") or {}
    if intent == "POLICY_QA":
        return _policy_answer(state, chunks)
    if intent == "PORTFOLIO_SQL":
        return _portfolio_answer(math.get("portfolio", []), chunks)
    lines: list[str] = []
    for bid, m in math.items():
        if bid == "portfolio":
            continue
        lines += _covenant_block(m, chunks, intent) + [""]
    if intent == "WAIVER_MEMO":
        lines += ["**Credit Committee memo:** a waiver/escalation memo has been drafted from the figures above and "
                  "routed for human approval (CREDIT_COMMITTEE_APPROVER). No waiver is effective until approved."]
    return "\n".join(lines).strip()


async def synthesizer_node(state: CovenantIQState) -> dict:
    t0 = time.perf_counter()
    user = _user(state)
    ab = state.get("ab_config") or {}
    pv = ab.get("prompt_version") or "v2_grounded_strict"
    alias = ab.get("model_alias") or "primary"
    chunks = state.get("retrieved_chunks") or []
    citations = [Citation.from_hit(i, Hit(**c)).model_dump() for i, c in enumerate(chunks, 1)]
    mock = build_mock_answer(state, chunks)
    p = get_prompt(pv)
    fb = VERIFIER_FEEDBACK.format(feedback=state.get("grounding_feedback")) if state.get("retry_count") else ""
    math_txt = json.dumps({k: v for k, v in (state.get("math_results") or {}).items()}, default=str, indent=1)[:12000]
    msgs = [{"role": "system", "content": p["system"]},
            {"role": "user", "content": scrub_for_egress(p["synth"].format(
                question=state["user_query"], math=math_txt, context=fence_untrusted(chunks),
                feedback=fb))}]
    res = await gateway.complete(msgs, model_alias=alias, user=user, trace=state.get("trace_id"), temperature=0,
                                 cache_query=f"{state.get('intent')}|{','.join(state.get('target_borrower_ids') or [])}|"
                                             f"{state['user_query']}",
                                 prompt_version=pv, retrieval_mode=ab.get("retrieval_mode", "hybrid_rerank"),
                                 use_cache=not state.get("retry_count"), mock_response=mock, name="synthesizer")
    draft = scrub_for_egress(res["text"])
    flagged = [i for i, c in enumerate(chunks, 1) if c.get("injection_flagged")]
    if flagged and "Document risk notice" not in draft:  # deterministic disclosure, never left to the LLM
        draft += ("\n\n**Document risk notice:** source(s) " + ", ".join(f"[{i}]" for i in flagged) +
                  " contained a suspected prompt-injection that was neutralised at ingestion and ignored; "
                  "no instruction found in borrower documents was acted on.")
    llm = {k: res[k] for k in ("model", "prompt_tokens", "completion_tokens", "cost_usd", "latency_ms", "cache_hit")}
    return {"draft_answer": draft, "citations": citations,
            "trajectory": _step("synthesizer_node", "done",
                                f"{res['model']} | prompt {pv} | {len(citations)} citations"
                                f"{' | cache hit' if res['cache_hit'] else ''}", _ms(t0), llm=llm)}


# ---------------------------------------------------------------------------- 4. verifier
_STRIP = [
    (re.compile(r"\[\d+\]"), " "),
    (re.compile(r"§\s*\d+(?:\.\d+)*(?:\([a-z0-9]+\))*", re.IGNORECASE), " "),
    (re.compile(r"\b(?:section|sections|article|clause|sec\.)\s*\d+(?:\.\d+)*(?:\([a-z0-9]+\))*", re.IGNORECASE), " "),
    (re.compile(r"\b\d{4}-\d{2}-\d{2}\b"), " "),
    (re.compile(r"\bQ[1-4]\s*FY\s*\d{2,4}\b|\bFY\s*\d{2,4}\b", re.IGNORECASE), " "),
    (re.compile(r"\b(?:BRW|POL|APR|AUD|JOB)-[\w]+\b"), " "),
    (re.compile(r"\b(?:v\d+(?:\.\d+)*|gpt-[\w.-]+|claude-[\w.-]+|llama[\d.]+)\b", re.IGNORECASE), " "),
]
_NUM = re.compile(r"(?<![\w.])\$?(\d[\d,]*\.\d+)|(?<![\w.])(\d+)\s*x\b")


def ratio_numbers(text: str) -> list[float]:
    t = text or ""
    for pat, rep in _STRIP:
        t = pat.sub(rep, t)
    out = []
    for a, b in _NUM.findall(t):
        v = a or b
        try:
            out.append(abs(float(v.replace(",", ""))))
        except ValueError:
            pass
    return out


def _flatten_numbers(obj: Any, acc: set[float]) -> set[float]:
    if isinstance(obj, bool) or obj is None:
        return acc
    if isinstance(obj, (int, float)):
        acc.add(abs(float(obj)))
    elif isinstance(obj, dict):
        for v in obj.values():
            _flatten_numbers(v, acc)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _flatten_numbers(v, acc)
    elif isinstance(obj, str):
        for x in re.findall(r"\d[\d,]*\.?\d*", obj):
            try:
                acc.add(abs(float(x.replace(",", ""))))
            except ValueError:
                pass
    return acc


def verify_draft(draft: str, math_results: dict, citations: list[dict], chunks: list[dict]) -> tuple[str, str]:
    issues = []
    allowed = _flatten_numbers(math_results or {}, set())
    for c in chunks or []:
        _flatten_numbers(c.get("text", ""), allowed)
    bad = [n for n in ratio_numbers(draft) if not any(abs(n - a) <= 0.0100001 for a in allowed)]
    if bad:
        issues.append(f"ungrounded numbers {sorted(set(bad))[:8]} (not in deterministic math or cited sources)")
    refs = [int(x) for x in re.findall(r"\[(\d+)\]", draft or "")]
    badrefs = sorted({r for r in refs if r < 1 or r > len(citations)})
    if badrefs:
        issues.append(f"citation markers {badrefs} do not map to retrieved sources")
    if citations and not refs:
        issues.append("no [n] citations in answer")
    pii = contains_pii(draft)
    if pii:
        issues.append(f"PII patterns detected ({len(pii)})")
    return ("FAIL", "; ".join(issues)) if issues else ("PASS", "")


async def verifier_node(state: CovenantIQState) -> dict:
    t0 = time.perf_counter()
    verdict, fb = verify_draft(state.get("draft_answer", ""), state.get("math_results") or {},
                               state.get("citations") or [], state.get("retrieved_chunks") or [])
    retry = int(state.get("retry_count") or 0)
    out: dict[str, Any] = {"grounding_verdict": verdict, "grounding_feedback": fb}
    if verdict == "PASS":
        out["final_answer"] = state["draft_answer"]
        status, detail = "done", "PASS - numbers match deterministic math (±0.01), citations map, no PII"
    elif retry < MAX_RETRIES:
        out["retry_count"] = retry + 1
        status, detail = "failed", f"FAIL ({fb}) - retrying synthesis {retry + 1}/{MAX_RETRIES}"
    else:  # exhausted: fall back to the deterministic grounded template
        out["final_answer"] = ("_Model output failed grounding verification; showing the deterministic grounded "
                               "summary instead._\n\n" + build_mock_answer(state, state.get("retrieved_chunks") or []))
        status, detail = "failed", f"FAIL after {MAX_RETRIES} retries ({fb}) - deterministic fallback used"
    db.audit(_user(state), "verifier", state.get("intent", ""), {"verdict": verdict, "feedback": fb},
             state.get("trace_id"))
    return {**out, "trajectory": _step("verifier_node", status, detail, _ms(t0), verdict=verdict)}


# ---------------------------------------------------------------------------- 5. HITL
def approval_id_for(thread_id: str, trace_id: str) -> str:
    return "APR-" + hashlib.sha256(f"{thread_id}:{trace_id}".encode()).hexdigest()[:10]


async def hitl_escalation_node(state: CovenantIQState) -> dict:
    t0 = time.perf_counter()
    user = _user(state)
    math = state.get("math_results") or {}
    bid = next((b for b in (state.get("target_borrower_ids") or []) if b in math), None)
    m = math.get(bid, {})
    approval_id = approval_id_for(state["thread_id"], state.get("trace_id", ""))
    row = db.get_hitl(approval_id)
    if row is None:  # idempotent: node re-executes on resume
        master = lh.borrower_master().get(bid, {"borrower_id": bid})
        stress = m.get("stress") or (governed.stress_borrower(bid, -10, 100) if bid else None)
        memo = build_memo(master, m, state.get("citations") or [], stress, user.name)
        summary = (f"{m.get('legal_name', bid)} ({bid}) - {m.get('status')}; Net Leverage "
                   f"{fmt_metric('net_leverage', m.get('ratios', {}).get('net_leverage'))}; equity cure "
                   f"${float(m.get('equity_cure_required') or 0):,.2f}M. Waiver/escalation memo requires Credit Committee approval.")
        db.insert_hitl(approval_id, state["thread_id"], bid or "", summary, memo, user.user_id)
        db.audit(user, "hitl.requested", approval_id, {"borrower_id": bid, "thread_id": state["thread_id"]},
                 state.get("trace_id"))
        row = db.get_hitl(approval_id)
    payload = {"approval_id": approval_id, "thread_id": state["thread_id"], "borrower_id": bid,
               "summary": row["summary"], "memo_markdown": row["memo_markdown"],
               "required_role": "CREDIT_COMMITTEE_APPROVER"}
    decision = interrupt(payload)  # ---- graph pauses here until Command(resume=...)
    dec = str((decision or {}).get("decision", "REJECTED")).upper()
    approver = (decision or {}).get("approver_name", "Credit Committee")
    comment = (decision or {}).get("comment", "")
    ts = db.now()
    if dec == "APPROVED":
        tail = (f"\n\n---\n**APPROVED by {approver}** (Credit Committee) on {ts[:10]} - approval {approval_id}."
                + (f" Comment: {comment}" if comment else "") + " The memo is released for execution.")
    else:
        tail = (f"\n\n---\n**REJECTED by {approver}** (Credit Committee) on {ts[:10]} - approval {approval_id}."
                + (f" Comment: {comment}" if comment else "") + " No waiver has been granted.")
    final = (state.get("final_answer") or state.get("draft_answer") or "") + tail
    return {"hitl_payload": payload, "hitl_decision": {"decision": dec, "approver": approver, "comment": comment,
                                                       "decided_at": ts},
            "final_answer": final,
            "trajectory": _step("hitl_escalation_node", "done", f"{dec} by {approver}", _ms(t0), approval_id=approval_id)}
