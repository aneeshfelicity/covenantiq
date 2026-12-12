import pytest

pytest.importorskip("fastmcp")
from fastmcp import Client

from mcp_server import server


async def _call(name, args, persona="maya", raw=False):
    import os

    os.environ["COVENANTIQ_PERSONA"] = persona
    os.environ.pop("COVENANTIQ_TOKEN", None)
    async with Client(server.mcp) as c:
        r = await c.call_tool(name, args)
        return r.data if not raw else r


async def test_tools_registered():
    async with Client(server.mcp) as c:
        names = {t.name for t in await c.list_tools()}
    assert names == {"search_credit_policies", "get_borrower_covenant_status", "run_covenant_stress_test",
                     "draft_credit_memo_section"}


async def test_maya_gets_helios():
    r = await _call("get_borrower_covenant_status", {"borrower_id": "BRW-001"})
    assert "4.49" in str(r)


async def test_not_found_is_uniform():
    a = await _call("get_borrower_covenant_status", {"borrower_id": "BRW-003"})
    b = await _call("get_borrower_covenant_status", {"borrower_id": "BRW-999"})
    assert a == b and a["error"] == "not_found"
    assert "Vanguard" not in str(a)


async def test_stress_bounds_rejected():
    with pytest.raises(Exception):  # noqa: B017
        await _call("run_covenant_stress_test", {"borrower_id": "BRW-001", "ebitda_shock_pct": -80, "rate_shock_bps": 0})
    with pytest.raises(Exception):  # noqa: B017
        await _call("run_covenant_stress_test", {"borrower_id": "BRW-001", "ebitda_shock_pct": -10, "rate_shock_bps": 900})


async def test_stress_helios():
    r = await _call("run_covenant_stress_test", {"borrower_id": "BRW-001", "ebitda_shock_pct": -10, "rate_shock_bps": 100})
    assert "4.99" in str(r) and "2.64" in str(r)


# ---------------- SDK against the FastAPI app (injected TestClient) ----------------
@pytest.fixture
def sdk():
    from fastapi.testclient import TestClient
    from smbc_ai_sdk import CovenantIQClient

    from backend.app.main import app

    with TestClient(app) as tc:
        yield CovenantIQClient("http://testserver", persona="maya", http_client=tc)


def test_sdk_status_and_notfound(sdk):
    from smbc_ai_sdk import CovenantIQNotFound

    assert "4.49" in str(sdk.get_covenant_status("BRW-001"))
    with pytest.raises(CovenantIQNotFound):
        sdk.get_covenant_status("BRW-003")
    with pytest.raises(CovenantIQNotFound):
        sdk.get_covenant_status("BRW-999")


def test_sdk_personas_and_stress(sdk):
    assert {p.persona_id for p in sdk.personas()} >= {"maya", "david", "elena", "kenji"}
    assert "4.99" in str(sdk.run_stress_test("BRW-001", -10, 100))


def test_sse_parser():
    from smbc_ai_sdk.client import _sse_lines

    ev = list(_sse_lines(["event: token", 'data: {"text": "hi"}', "", "event: done", 'data: {"ok": true}', ""]))
    assert ev == [("token", {"text": "hi"}), ("done", {"ok": True})]
