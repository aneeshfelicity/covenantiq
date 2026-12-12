"""Deterministic covenant math engine. Decimal only, ROUND_HALF_UP 2dp. No LLM involvement (SR 11-7)."""
from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

TWO = Decimal("0.01")


def D(x: Any) -> Decimal:
    if isinstance(x, Decimal):
        return x
    return Decimal(str(x))


def q2(x: Any) -> Decimal:
    return D(x).quantize(TWO, rounding=ROUND_HALF_UP)


def _g(fin: dict, *names: str, default: Any = 0) -> Decimal:
    for n in names:
        if n in fin and fin[n] is not None:
            return D(fin[n])
    return D(default)


def _div(a: Decimal, b: Decimal) -> Decimal:
    return q2(a / b) if b != 0 else Decimal("0.00")


def compute_ratios(fin: dict) -> dict:
    debt = _g(fin, "total_debt_m", "total_debt", "debt")
    cash = _g(fin, "cash_m", "cash")
    ebitda = _g(fin, "ebitda_m", "ebitda")
    interest = _g(fin, "cash_interest_m", "cash_interest")
    undrawn = _g(fin, "undrawn_revolver_m", "undrawn_revolver", "undrawn")
    capex = _g(fin, "maintenance_capex_m", "maintenance_capex")
    prin = _g(fin, "scheduled_principal_m", "scheduled_principal")
    net_debt = debt - cash
    return {
        "net_debt": q2(net_debt),
        "net_leverage": _div(net_debt, ebitda),
        "interest_coverage": _div(ebitda, interest),
        "liquidity": q2(cash + undrawn),
        "dscr": _div(ebitda - capex, prin + interest),
    }


def equity_cure_required(net_debt: Any, cap: Any, ebitda: Any) -> Decimal:
    return q2(max(Decimal(0), D(net_debt) - D(cap) * D(ebitda)))


def _to_date(v: Any) -> date | None:
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v)[:10])


def _passed(op: str, actual: Decimal, thr: Decimal) -> bool:
    return actual <= thr if op == "<=" else actual >= thr


def _headroom(op: str, actual: Decimal, thr: Decimal) -> Decimal:
    return q2(thr - actual) if op == "<=" else q2(actual - thr)


def evaluate_covenants(fin: dict, rules: list[dict], as_of: date = date(2026, 9, 30),
                       aml_flag: bool = False) -> dict:
    ratios = compute_ratios(fin)
    ebitda = _g(fin, "ebitda_m", "ebitda")
    checks: list[dict] = []
    nl_cap: Decimal | None = None
    for r in rules:
        metric = r["metric"]
        if metric not in ratios or metric == "net_debt":
            continue  # e.g. acquisition_cap: transactional basket, not ratio-tested
        ef, et = _to_date(r.get("effective_from")), _to_date(r.get("effective_to"))
        if (ef and ef > as_of) or (et and et < as_of):
            continue
        thr, actual, op = D(r["threshold"]), ratios[metric], r["operator"]
        ok = _passed(op, actual, thr)
        if metric == "net_leverage":
            nl_cap = thr
        checks.append({
            "metric": metric, "operator": op, "threshold": thr, "actual": actual,
            "headroom": _headroom(op, actual, thr), "passed": ok,
            "clause_ref": r.get("clause_ref"), "cure_days": r.get("cure_days"),
        })

    nl_failed = any(c["metric"] == "net_leverage" and not c["passed"] for c in checks)
    cure = equity_cure_required(ratios["net_debt"], nl_cap, ebitda) if (nl_failed and nl_cap is not None) else Decimal("0.00")

    nxt = None
    future = sorted(
        [r for r in rules if r["metric"] == "net_leverage" and _to_date(r.get("effective_from")) and _to_date(r["effective_from"]) > as_of],
        key=lambda r: _to_date(r["effective_from"]),
    )
    if future:
        r = future[0]
        cap = D(r["threshold"])
        proj = ratios["net_leverage"]
        hr = q2(cap - proj)
        nxt = {"date": _to_date(r["effective_from"]).isoformat(), "cap": cap,
               "projected_net_leverage": proj, "projected_headroom": hr,
               "projected_breach": hr < 0, "clause_ref": r.get("clause_ref")}

    if aml_flag:
        status = "AML_EDD_HOLD"
    elif any(not c["passed"] for c in checks):
        status = "ACTIVE_BREACH"
    elif nxt and nxt["projected_breach"]:
        status = "WATCHLIST_STEPDOWN"
    else:
        status = "COMPLIANT"
    return {"ratios": ratios, "checks": checks, "status": status, "equity_cure_required": cure,
            "next_stepdown": nxt, "requires_hitl_escalation": status in ("ACTIVE_BREACH", "AML_EDD_HOLD"),
            "as_of": as_of.isoformat()}


def stress_test(fin: dict, rules: list[dict], ebitda_shock_pct: float, rate_shock_bps: int,
                as_of: date = date(2026, 9, 30), aml_flag: bool = False) -> dict:
    if not -50 <= float(ebitda_shock_pct) <= 50:
        raise ValueError("ebitda_shock_pct must be within +/-50")
    if not -500 <= int(rate_shock_bps) <= 500:
        raise ValueError("rate_shock_bps must be within +/-500")
    pct, bps = D(ebitda_shock_pct), D(int(rate_shock_bps))
    ebitda = _g(fin, "ebitda_m", "ebitda")
    interest = _g(fin, "cash_interest_m", "cash_interest")
    floating = _g(fin, "floating_debt_m", "floating_debt")
    new_e = q2(ebitda * (1 + pct / 100))
    new_i = q2(interest + floating * bps / 10000)
    shocked = dict(fin)
    for k in ("ebitda_m", "ebitda"):
        if k in shocked:
            shocked[k] = new_e
    shocked.setdefault("ebitda_m", new_e)
    for k in ("cash_interest_m", "cash_interest"):
        if k in shocked:
            shocked[k] = new_i
    shocked.setdefault("cash_interest_m", new_i)
    before = evaluate_covenants(fin, rules, as_of, aml_flag)
    after = evaluate_covenants(shocked, rules, as_of, aml_flag)
    was_ok = {c["metric"] for c in before["checks"] if c["passed"]}
    new_breaches = [c["metric"] for c in after["checks"] if not c["passed"] and c["metric"] in was_ok]
    return {
        "inputs": {"ebitda_shock_pct": float(pct), "rate_shock_bps": int(bps),
                   "ebitda_before": q2(ebitda), "ebitda_after": new_e,
                   "cash_interest_before": q2(interest), "cash_interest_after": new_i},
        "before": before, "after": after, "new_breaches": new_breaches,
        "escalation_required": bool(new_breaches) or after["requires_hitl_escalation"],
        "equity_cure_required_after": after["equity_cure_required"],
    }


def to_jsonable(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, dict):
        return {k: to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    return obj
