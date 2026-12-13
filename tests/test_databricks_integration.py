"""Opt-in live test against a real Databricks workspace (bundle job already run).

Runs only when DATABRICKS_HOST is exported in the shell (the .env value alone does not enable it), e.g.
`DATABRICKS_HOST=... DATABRICKS_TOKEN=... pytest -m databricks`. Uses DATABRICKS_WAREHOUSE_ID from .env.
"""
from __future__ import annotations

import os

import pytest

from backend.app.config import settings
from backend.app.security.rls import NotFoundAntiOracle, scope_desks
from backend.app.tools import governed
from backend.app.tools import lakehouse_sql as lh
from evals._common import user_for_persona

pytestmark = [pytest.mark.databricks,
              pytest.mark.skipif(not os.environ.get("DATABRICKS_HOST"), reason="DATABRICKS_HOST not exported")]


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setattr(settings, "lakehouse_backend", "databricks")
    lh.refresh()
    yield
    lh.refresh()


def test_live_gold_and_anti_oracle(live):
    maya = user_for_persona("maya")
    st = governed.get_borrower_covenant_status(maya, "BRW-001")
    assert st["net_leverage"] == pytest.approx(4.49)
    assert st["evaluation"]["equity_cure_required"] == pytest.approx(34.5)
    with pytest.raises(NotFoundAntiOracle):
        governed.get_borrower_covenant_status(maya, "BRW-003")


def test_live_sql_rls_and_guard(live):
    maya = user_for_persona("maya")
    rows = lh.query(maya, "SELECT borrower_id, desk_code FROM v_gold_status")["rows"]
    assert {r["desk_code"] for r in rows} == {"ENERGY_INFRA"}
    with pytest.raises(lh.SQLGuardError):
        lh.query(maya, "SELECT * FROM workspace.covenantiq.gold_borrower_covenant_status")


def test_live_vector_search(monkeypatch):
    from backend.app.rag import databricks_vs

    maya = user_for_persona("maya")
    res = databricks_vs.query("maximum net leverage ratio equity cure", scope_desks(maya), None, 5)
    assert res and all(isinstance(s, float) for _, s in res)
