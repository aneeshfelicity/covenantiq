"""LAKEHOUSE_BACKEND / VECTOR_BACKEND = databricks, fully offline.

A fake DB-API connection stands in for the SQL warehouse: full-table reads are served from the local Delta tables and
analyst queries are executed by DuckDB after translating the warehouse SQL (backticks, named params), so the RLS CTEs
built in app code are exercised for real.
"""
from __future__ import annotations

import json
import re
import threading
import time

import duckdb
import pytest
from deltalake import DeltaTable

from backend.app.config import Settings, delta_path, settings
from backend.app.security.rls import NotFoundAntiOracle
from backend.app.tools import databricks_sql as dbx
from backend.app.tools import governed
from backend.app.tools import lakehouse_sql as lh
from evals._common import user_for_persona

FQ = re.compile(r"`workspace`\.`covenantiq`\.`(\w+)`")


def _local(table: str):
    layer = table.split("_")[0]
    return DeltaTable(str(delta_path(layer, table))).to_pyarrow_table()


class FakeCursor:
    def __init__(self, conn):
        self.conn, self.description, self._rows, self._arrow, self.cancelled = conn, None, [], None, False

    def execute(self, sql, params=None):
        self.conn.executed.append((sql, dict(params or {})))
        if self.conn.block_s:
            t0 = time.monotonic()
            while not self.cancelled and time.monotonic() - t0 < self.conn.block_s:
                time.sleep(0.01)
            if self.cancelled:
                raise RuntimeError("statement cancelled")
        m = re.fullmatch(r"SELECT \* FROM `workspace`\.`covenantiq`\.`(\w+)`", sql)
        if m:
            self._arrow = _local(m.group(1))
            return
        con = duckdb.connect(":memory:")
        for t in set(FQ.findall(sql)):
            con.register(f"src_{t}", _local(t))
        q = FQ.sub(lambda mm: f"src_{mm.group(1)}", sql).replace("`", '"')
        for k, v in sorted((params or {}).items(), key=lambda kv: -len(kv[0])):
            q = q.replace(f":{k}", "'" + str(v).replace("'", "''") + "'")
        cur = con.execute(q)
        self.description = cur.description
        self._rows = cur.fetchall()

    def fetchall_arrow(self):
        return self._arrow

    def fetchall(self):
        return self._rows

    def cancel(self):
        self.cancelled = True

    def close(self):
        pass


class FakeConn:
    def __init__(self, block_s: float = 0.0):
        self.executed: list[tuple[str, dict]] = []
        self.block_s = block_s

    def cursor(self):
        return FakeCursor(self)

    def close(self):
        pass


@pytest.fixture
def fake_dbx(monkeypatch):
    conn = FakeConn()
    monkeypatch.setattr(settings, "lakehouse_backend", "databricks")
    monkeypatch.setattr(settings, "databricks_catalog", "workspace")
    monkeypatch.setattr(settings, "databricks_schema", "covenantiq")
    dbx.set_connection_factory(lambda: conn)
    lh.refresh()
    yield conn
    dbx.set_connection_factory(None)
    lh.refresh()


def test_backend_switch_validation():
    assert Settings(lakehouse_backend="DataBricks", vector_backend="qdrant").lakehouse_backend == "databricks"
    with pytest.raises(ValueError):
        Settings(lakehouse_backend="snowflake")
    with pytest.raises(ValueError):
        Settings(vector_backend="pinecone")


def test_defaults_are_offline():
    assert settings.lakehouse_backend == "local" and settings.vector_backend == "qdrant"


def test_reads_go_through_warehouse(fake_dbx):
    rows = lh.read_rows("gold", "gold_borrower_covenant_status")
    assert len(rows) == 4
    assert fake_dbx.executed[-1][0] == "SELECT * FROM `workspace`.`covenantiq`.`gold_borrower_covenant_status`"
    n = len(fake_dbx.executed)
    lh.read_rows("gold", "gold_borrower_covenant_status")
    assert len(fake_dbx.executed) == n  # TTL cache


def test_fq_rejects_unlisted_table_and_bad_schema(monkeypatch):
    with pytest.raises(KeyError):
        dbx.fq("users")
    monkeypatch.setattr(settings, "databricks_schema", "x`; DROP")
    with pytest.raises(dbx.DatabricksConfigError):
        dbx.fq("gold_borrower_covenant_status")


def test_governed_tools_on_databricks(fake_dbx):
    maya = user_for_persona("maya")
    st = governed.get_borrower_covenant_status(maya, "BRW-001")
    assert st["net_leverage"] == pytest.approx(4.49) and st["status"] == "ACTIVE_BREACH"
    assert st["evaluation"]["equity_cure_required"] == pytest.approx(34.5)
    for bid in ("BRW-003", "BRW-999"):  # unauthorized and missing are indistinguishable
        with pytest.raises(NotFoundAntiOracle) as e:
            governed.get_borrower_covenant_status(maya, bid)
        assert e.value.detail == "Resource not found or not accessible."


def test_query_enforces_desk_rls_in_app_code(fake_dbx):
    maya = user_for_persona("maya")
    res = lh.query(maya, "SELECT borrower_id, desk_code FROM v_gold_status")
    assert res["backend"] == "databricks" and {r["desk_code"] for r in res["rows"]} == {"ENERGY_INFRA"}
    sql, params = fake_dbx.executed[-1]
    assert set(params.values()) <= {"ENERGY_INFRA", "GLOBAL_POLICY", "BRW-001"}
    assert "desk_code IN (" in sql and sql.rstrip().endswith("LIMIT 50")
    assert "raw_" not in sql.split("SELECT * FROM (")[0]  # withheld columns never selected
    fin = lh.query(maya, "SELECT borrower_id FROM silver_borrower_financials")["rows"]
    assert {r["borrower_id"] for r in fin} == {"BRW-001"}
    chunks = lh.query(maya, "SELECT DISTINCT desk_code FROM silver_document_chunks")["rows"]
    assert {r["desk_code"] for r in chunks} <= {"ENERGY_INFRA", "GLOBAL_POLICY"}


def test_query_row_cap_and_user_ctes(fake_dbx):
    kenji = user_for_persona("kenji")
    res = lh.query(kenji, "SELECT chunk_id FROM silver_document_chunks LIMIT 1000")
    assert res["row_count"] == 50
    res = lh.query(kenji, "WITH b AS (SELECT borrower_id, net_leverage FROM gold_borrower_covenant_status) "
                          "SELECT g.borrower_id FROM b g JOIN v_borrowers m ON g.borrower_id = m.borrower_id")
    assert res["row_count"] == 4


@pytest.mark.parametrize("sql", [
    "DROP TABLE gold_borrower_covenant_status",
    "SELECT * FROM bronze_documents",
    "SELECT 1; DROP TABLE x",
    "SELECT * FROM workspace.covenantiq.gold_borrower_covenant_status",
    "SELECT * FROM covenantiq.gold_borrower_covenant_status",
    "SELECT * FROM `gold_borrower_covenant_status`",
    "SELECT * FROM samples.tpch.orders",
    "SELECT * FROM read_files('/Volumes/workspace/covenantiq/raw/feeds')",
    "SELECT * FROM identifier('gold_borrower_covenant_status')",
    "SELECT reflect('java.lang.Runtime', 'getRuntime')",
    "SELECT current_user()",
    "SELECT * FROM v_gold_status g, silver_borrower_master m",
    "WITH gold_borrower_covenant_status AS (SELECT 1 AS x) SELECT * FROM gold_borrower_covenant_status",
    "SELECT * FROM some_other_table",
    "SELECT ai_query('databricks-gpt-oss-20b', 'hi')",
    "SELECT * FROM table_changes('silver_document_chunks', 0)",
])
def test_databricks_guard_rejects_without_executing(fake_dbx, sql):
    with pytest.raises(lh.SQLGuardError):
        lh.query(user_for_persona("kenji"), sql)
    assert not [s for s, _ in fake_dbx.executed if "SELECT * FROM (" in s]


def test_query_timeout_cancels_statement(monkeypatch):
    conn = FakeConn(block_s=5.0)
    monkeypatch.setattr(settings, "databricks_query_timeout_s", 0.2)
    dbx.set_connection_factory(lambda: conn)
    try:
        t0 = time.monotonic()
        with pytest.raises(RuntimeError, match="cancelled"):
            dbx.execute("SELECT 1")
        assert time.monotonic() - t0 < 2.0
    finally:
        dbx.set_connection_factory(None)


# ------------------------------------------------------------------ Vector Search dense leg
@pytest.fixture
def fake_vs(monkeypatch):
    from backend.app.rag import databricks_vs
    from backend.app.rag.retriever import Retriever

    calls: list[dict] = []
    chunks = {r["chunk_id"]: r for r in _local("silver_document_chunks").to_pylist()}

    def transport(index, body):
        calls.append({"index": index, **body})
        rows = [[cid, r["desk_code"], 0.9 - i * 0.001] for i, (cid, r) in enumerate(chunks.items())]
        return {"manifest": {"columns": [{"name": "chunk_id"}, {"name": "desk_code"}, {"name": "score"}]},
                "result": {"data_array": rows[:40]}}  # deliberately ignores the filter: app must re-check

    monkeypatch.setattr(settings, "vector_backend", "databricks")
    monkeypatch.setenv("RERANKER", "lexical")
    databricks_vs.set_transport(transport)
    yield Retriever(), calls
    databricks_vs.set_transport(None)


def test_vector_search_desk_prefilter_and_defence_in_depth(fake_vs):
    r, calls = fake_vs
    assert r.qdrant_mode == "databricks-vector-search" and r.embedding_backend.startswith("databricks:")
    maya = user_for_persona("maya")
    from backend.app.security.rls import scope_desks

    hits = r.search("maximum net leverage ratio equity cure", scope_desks(maya), top_k=5)
    assert hits and all(h.desk_code in {"ENERGY_INFRA", "GLOBAL_POLICY"} for h in hits)
    f = json.loads(calls[-1]["filters_json"])
    assert f["desk_code"] == ["ENERGY_INFRA", "GLOBAL_POLICY"] and calls[-1]["query_type"] == "ANN"
    assert any(h.dense_score is not None for h in hits) and any(h.bm25_score is not None for h in hits)


def test_vector_search_failure_is_visible_not_silent(fake_vs):
    from backend.app.rag import databricks_vs

    r, _ = fake_vs

    def boom(index, body):
        raise databricks_vs.VectorSearchError("HTTP 503")

    databricks_vs.set_transport(boom)
    hits = r.search("equity cure", ["ENERGY_INFRA", "GLOBAL_POLICY"], top_k=3)
    assert hits and all(h.dense_score is None for h in hits)  # BM25-only, flagged below
    assert "503" in r.debug("equity cure", ["ENERGY_INFRA", "GLOBAL_POLICY"])["dense_error"]


def test_vector_search_refuses_unscoped_query():
    from backend.app.rag import databricks_vs

    with pytest.raises(databricks_vs.VectorSearchError):
        databricks_vs.build_filters([], None)


def test_mlflow_databricks_tracking(monkeypatch):
    from backend.app.observability import mlflow_client

    monkeypatch.setattr(settings, "mlflow_tracking_uri", "databricks")
    monkeypatch.setattr(settings, "mlflow_experiment", "/Users/someone/covenantiq-evals")
    assert mlflow_client._tracking_uri() == "databricks"
    assert mlflow_client.experiment_name() == "/Users/someone/covenantiq-evals"
    monkeypatch.setattr(settings, "mlflow_tracking_uri", "")
    monkeypatch.setattr(settings, "mlflow_experiment", "")
    assert mlflow_client._tracking_uri().startswith("sqlite:///") and mlflow_client.experiment_name() == "covenantiq-evals"


def test_threads_share_one_connection(fake_dbx):
    out = []
    ts = [threading.Thread(target=lambda: out.append(len(lh.read_rows("silver", "silver_covenant_rules"))))
          for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert out and all(n == out[0] for n in out)
