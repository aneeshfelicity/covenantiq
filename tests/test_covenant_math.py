import json
from decimal import Decimal

import pytest

from backend.app.config import settings
from backend.app.tools.covenant_math import (
    compute_ratios,
    equity_cure_required,
    evaluate_covenants,
    stress_test,
    to_jsonable,
)

FIN = {f["borrower_id"]: f for f in json.loads((settings.raw_feeds / "borrower_financials.json").read_text("utf-8"))}
RULES = json.loads((settings.raw_feeds / "covenant_rules.json").read_text("utf-8"))


def rules(b):
    return [r for r in RULES if r["borrower_id"] == b]


def ev(b, **kw):
    return evaluate_covenants(FIN[b], rules(b), **kw)


def test_helios_breach():
    e = ev("BRW-001")
    r = e["ratios"]
    assert r["net_debt"] == Decimal("638.00") and r["net_leverage"] == Decimal("4.49")
    assert r["interest_coverage"] == Decimal("3.19") and r["liquidity"] == Decimal("80.00") and r["dscr"] == Decimal("1.76")
    nl = next(c for c in e["checks"] if c["metric"] == "net_leverage")
    assert nl["headroom"] == Decimal("-0.24") and not nl["passed"] and nl["cure_days"] == 10
    assert e["equity_cure_required"] == Decimal("34.50")
    assert e["status"] == "ACTIVE_BREACH" and e["requires_hitl_escalation"]


def test_pacific_compliant():
    e = ev("BRW-002")
    assert (e["ratios"]["net_leverage"], e["ratios"]["interest_coverage"], e["ratios"]["liquidity"]) == (
        Decimal("3.05"), Decimal("4.58"), Decimal("120.00"))
    assert e["status"] == "COMPLIANT" and not e["requires_hitl_escalation"]


def test_vanguard_stepdown():
    e = ev("BRW-003")
    assert e["ratios"]["net_leverage"] == Decimal("3.88") and e["ratios"]["interest_coverage"] == Decimal("3.71")
    assert e["ratios"]["liquidity"] == Decimal("160.00")
    s = e["next_stepdown"]
    assert s["date"] == "2027-01-01" and s["cap"] == Decimal("3.75") and s["projected_headroom"] == Decimal("-0.13")
    assert s["projected_breach"] and e["status"] == "WATCHLIST_STEPDOWN"


def test_aegis_aml():
    assert ev("BRW-004")["status"] == "COMPLIANT"
    e = ev("BRW-004", aml_flag=True)
    r = e["ratios"]
    assert r["dscr"] == Decimal("1.29") and r["net_leverage"] == Decimal("2.76")
    assert r["interest_coverage"] == Decimal("3.25") and r["liquidity"] == Decimal("88.00")
    assert e["status"] == "AML_EDD_HOLD" and e["requires_hitl_escalation"]


def test_cure_and_ratios():
    assert equity_cure_required(638, 4.25, 142) == Decimal("34.50")
    assert equity_cure_required(100, 4.25, 142) == Decimal("0.00")
    assert compute_ratios(FIN["BRW-001"])["net_leverage"] == Decimal("4.49")


def test_stress_helios():
    s = stress_test(FIN["BRW-001"], rules("BRW-001"), -10, 100)
    assert s["inputs"]["ebitda_after"] == Decimal("127.80") and s["inputs"]["cash_interest_after"] == Decimal("48.50")
    assert s["after"]["ratios"]["net_leverage"] == Decimal("4.99")
    assert s["after"]["ratios"]["interest_coverage"] == Decimal("2.64")
    assert "interest_coverage" in s["new_breaches"] and s["escalation_required"]
    assert json.dumps(to_jsonable(s))


@pytest.mark.parametrize("pct,bps", [(-60, 0), (60, 0), (0, 600), (0, -501)])
def test_stress_bounds(pct, bps):
    with pytest.raises(ValueError):
        stress_test(FIN["BRW-001"], rules("BRW-001"), pct, bps)
