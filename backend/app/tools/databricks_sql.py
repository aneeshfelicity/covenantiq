"""Databricks SQL warehouse access for LAKEHOUSE_BACKEND=databricks (Unity Catalog tables built by the bundle job).

Only allowlisted CovenantIQ tables can be addressed, names are validated identifiers, every statement runs with a
cancel timer, and the connection factory is injectable so unit tests never touch the network. Callers in
`lakehouse_sql` keep enforcing desk RLS, column withholding and the row cap in app code (defence in depth on top of
the Unity Catalog row filter / column masks).
"""
from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from typing import Any

import pyarrow as pa

from backend.app.config import settings

log = logging.getLogger("covenantiq.databricks_sql")

TABLES = {
    "bronze_loan_exposures", "bronze_borrower_financials", "bronze_documents",
    "silver_borrower_master", "silver_borrower_financials", "silver_covenant_rules", "silver_document_chunks",
    "gold_borrower_covenant_status", "gold_rls_desk_entitlements",
}
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")

_factory: Callable[[], Any] | None = None
_conn: Any = None
_conn_lock = threading.Lock()


class DatabricksConfigError(RuntimeError):
    pass


def set_connection_factory(factory: Callable[[], Any] | None) -> None:
    """Test seam: install a fake DB-API connection factory (None restores the real connector)."""
    global _factory
    close()
    _factory = factory


def close() -> None:
    global _conn
    with _conn_lock:
        if _conn is not None:
            try:
                _conn.close()
            except Exception:  # noqa: BLE001
                pass
        _conn = None


def fq(table: str) -> str:
    """Fully-qualified, quoted name for an allowlisted table."""
    if table not in TABLES:
        raise KeyError(f"table not allowlisted: {table}")
    cat, sch = settings.databricks_catalog, settings.databricks_schema
    if not (_IDENT.match(cat) and _IDENT.match(sch)):
        raise DatabricksConfigError("DATABRICKS_CATALOG / DATABRICKS_SCHEMA must be plain identifiers.")
    return f"`{cat}`.`{sch}`.`{table}`"


def _real_connect():
    from databricks import sql

    host = settings.databricks_host.replace("https://", "").replace("http://", "").strip().rstrip("/")
    token = settings.databricks_token.get_secret_value()
    wid = settings.databricks_warehouse_id
    if not (host and token and wid):
        raise DatabricksConfigError("LAKEHOUSE_BACKEND=databricks needs DATABRICKS_HOST, DATABRICKS_TOKEN and "
                                    "DATABRICKS_WAREHOUSE_ID.")
    return sql.connect(server_hostname=host, http_path=f"/sql/1.0/warehouses/{wid}", access_token=token,
                       session_configuration={"STATEMENT_TIMEOUT": str(int(settings.databricks_query_timeout_s))},
                       user_agent_entry="covenantiq")


def _connection():
    global _conn
    with _conn_lock:
        if _conn is None:
            _conn = (_factory or _real_connect)()
        return _conn


def _run(sql: str, params: dict | None, timeout_s: float | None, arrow: bool):
    timeout = float(timeout_s or settings.databricks_query_timeout_s)
    for attempt in (1, 2):  # one reconnect on a dropped session
        conn = _connection()
        cur = conn.cursor()
        timer = threading.Timer(timeout, cur.cancel)  # client-side cancel on top of the server STATEMENT_TIMEOUT
        timer.start()
        try:
            cur.execute(sql, params or None)
            if arrow:
                return cur.fetchall_arrow()
            cols = [d[0] for d in (cur.description or [])]
            return cols, [tuple(r) for r in cur.fetchall()]
        except Exception as e:
            if attempt == 1 and _factory is None and "session" in str(e).lower():
                log.warning("Databricks session dropped (%s); reconnecting", str(e)[:120])
                close()
                continue
            raise
        finally:
            timer.cancel()
            try:
                cur.close()
            except Exception:  # noqa: BLE001
                pass
    raise RuntimeError("unreachable")


def execute(sql: str, params: dict | None = None, timeout_s: float | None = None) -> tuple[list[str], list[tuple]]:
    return _run(sql, params, timeout_s, arrow=False)


def read_table(table: str) -> pa.Table:
    """Full read of one allowlisted table (internal use; callers apply RLS before anything leaves the process)."""
    t = _run(f"SELECT * FROM {fq(table)}", None, None, arrow=True)
    return t if isinstance(t, pa.Table) else pa.Table.from_pylist(list(t or []))


import atexit

atexit.register(close)  # close the warehouse session before interpreter teardown
