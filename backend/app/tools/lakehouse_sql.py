"""Read-only, RLS-bound DuckDB access to the Delta lakehouse.

Security model: unauthorized rows never enter the per-request DuckDB connection - each Arrow table is filtered to the
caller's desks in Python *before* registration, external file access is disabled, and only single SELECT/WITH
statements are accepted, wrapped in an outer LIMIT <= 50.
"""
from __future__ import annotations

import json
import re
import threading
import warnings
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc

from backend.app.config import delta_path, settings
from backend.app.security.rls import GLOBAL_POLICY, ROW_CAP, scope_desks

warnings.filterwarnings("ignore", category=DeprecationWarning, module="deltalake")

LAYERS = {
    "bronze": ["bronze_loan_exposures", "bronze_borrower_financials", "bronze_documents"],
    "silver": ["silver_borrower_master", "silver_borrower_financials", "silver_covenant_rules", "silver_document_chunks"],
    "gold": ["gold_borrower_covenant_status", "gold_rls_desk_entitlements"],
}
QUERYABLE = LAYERS["silver"] + LAYERS["gold"]
VIEW_ALIASES = {"v_gold_status": "gold_borrower_covenant_status", "v_borrowers": "silver_borrower_master",
                "v_financials": "silver_borrower_financials", "v_covenant_rules": "silver_covenant_rules"}
QUERY_TIMEOUT_S = 10.0
WITHHELD = re.compile(r"^raw_")
MASKED_HINT = re.compile(r"(_masked|_redacted)$")

_cache: dict[str, tuple[int, pa.Table]] = {}
_lock = threading.Lock()


class SQLGuardError(ValueError):
    pass


def _read(layer: str, table: str) -> pa.Table:
    from deltalake import DeltaTable

    p = delta_path(layer, table)
    with _lock:
        dt = DeltaTable(str(p))
        v = dt.version()
        hit = _cache.get(str(p))
        if hit and hit[0] == v:
            return hit[1]
        t = dt.to_pyarrow_table()
        _cache[str(p)] = (v, t)
        return t


def refresh() -> None:
    with _lock:
        _cache.clear()


def read_rows(layer: str, table: str) -> list[dict]:
    return _read(layer, table).to_pylist()


def borrower_master() -> dict[str, dict]:
    """Unfiltered master index (internal use only: RLS checks + name resolution). Never return directly to users."""
    try:
        rows = read_rows("silver", "silver_borrower_master")
    except Exception:
        rows = read_rows("gold", "gold_borrower_covenant_status")
    return {r["borrower_id"]: r for r in rows}


def _borrower_desk() -> dict[str, str]:
    return {k: v.get("desk_code") for k, v in borrower_master().items()}


def _rls_filter(user: Any, table: pa.Table) -> pa.Table:
    scope = [d for d in scope_desks(user)]
    if "desk_code" in table.column_names:
        return table.filter(pc.is_in(table["desk_code"], value_set=pa.array(scope)))
    if "borrower_id" in table.column_names:
        desks = _borrower_desk()
        ok = [b for b, d in desks.items() if d in scope]
        return table.filter(pc.is_in(table["borrower_id"], value_set=pa.array(ok, type=pa.string())))
    return table


def _safe_columns(layer: str, table: pa.Table) -> tuple[pa.Table, list[str], list[str]]:
    withheld = [c for c in table.column_names if WITHHELD.match(c) or (layer == "bronze" and c in ("raw_text",))]
    keep = [c for c in table.column_names if c not in withheld]
    masked = [c for c in keep if MASKED_HINT.search(c)]
    return table.select(keep), withheld, masked


def _bronze_with_desk(table_name: str, t: pa.Table) -> pa.Table:
    """Bronze tables lack desk_code; derive it (borrower master, or doc_id prefix for documents)."""
    desks = _borrower_desk()
    if "borrower_id" in t.column_names:
        col = [desks.get(b) for b in t["borrower_id"].to_pylist()]
    elif "doc_id" in t.column_names:
        col = [desks.get(str(d)[:7], GLOBAL_POLICY if str(d).startswith("POL-") else None)
               for d in t["doc_id"].to_pylist()]
    else:
        return t
    return t.append_column("desk_code", pa.array(col, type=pa.string()))


def get_table(user: Any, layer: str, table: str, limit: int = 50) -> dict:
    if layer not in LAYERS or table not in LAYERS[layer]:
        raise KeyError(f"{layer}.{table}")
    t = _read(layer, table)
    if layer == "bronze":
        t = _bronze_with_desk(table, t)
    t = _rls_filter(user, t)
    t, withheld, masked = _safe_columns(layer, t)
    n = max(0, min(int(limit or ROW_CAP), ROW_CAP))
    rows = t.slice(0, n).to_pylist()
    return {"columns": t.column_names, "rows": _jsonable(rows), "row_count": len(rows), "total_visible_rows": t.num_rows,
            "rls_applied": True, "masked_columns": masked, "withheld_columns": withheld, "layer": layer, "table": table}


_FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|create|replace|attach|detach|copy|export|import|install|load|pragma|set|"
    r"reset|call|checkpoint|vacuum|grant|revoke|truncate|merge|read_csv\w*|read_parquet|read_json\w*|parquet_scan|"
    r"delta_scan|iceberg_scan|glob|read_text|read_blob|httpfs|duckdb_\w+|sqlite_\w+|getenv)\b", re.IGNORECASE)


def guard_sql(sql: str) -> str:
    s = (sql or "").strip().rstrip(";").strip()
    if not s:
        raise SQLGuardError("Empty query.")
    stripped = re.sub(r"'(?:[^']|'')*'", "''", s)  # ignore string literal contents for structural checks
    if ";" in stripped:
        raise SQLGuardError("Multiple statements are not allowed.")
    if "--" in stripped or "/*" in stripped:
        raise SQLGuardError("SQL comments are not allowed.")
    if not re.match(r"^\s*(select|with)\b", stripped, re.IGNORECASE):
        raise SQLGuardError("Only read-only SELECT queries are allowed.")
    if _FORBIDDEN.search(stripped):
        raise SQLGuardError("Query contains a forbidden keyword or function.")
    if re.search(r"\bbronze_\w+|\braw_\w+", stripped, re.IGNORECASE):
        raise SQLGuardError("Bronze/raw layer access is not permitted via SQL.")
    return s


def _connect_for(user: Any):
    import duckdb

    con = duckdb.connect(":memory:")
    for name in QUERYABLE:
        try:
            t = _rls_filter(user, _read("silver" if name.startswith("silver") else "gold", name))
            t, _, _ = _safe_columns("silver", t)
            con.register(name, t)
        except Exception:
            continue
    for alias, base in VIEW_ALIASES.items():
        try:
            con.execute(f"CREATE TEMP VIEW {alias} AS SELECT * FROM {base}")
        except Exception:
            pass
    con.execute("SET enable_external_access=false")
    con.execute("SET memory_limit='512MB'")  # resource caps against runaway analyst SQL
    con.execute("SET threads=2")
    con.execute("SET lock_configuration=true")
    return con


def query(user: Any, sql: str, limit: int = ROW_CAP) -> dict:
    s = guard_sql(sql)
    n = max(1, min(int(limit or ROW_CAP), ROW_CAP))
    con = _connect_for(user)
    timer = threading.Timer(QUERY_TIMEOUT_S, con.interrupt)  # cancels the query if it runs too long
    timer.start()
    try:
        cur = con.execute(f"SELECT * FROM ({s}) AS _q LIMIT {n}")
        cols = [d[0] for d in cur.description]
        rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        timer.cancel()
        con.close()
    return {"columns": cols, "rows": _jsonable(rows), "row_count": len(rows), "rls_applied": True, "row_cap": ROW_CAP,
            "sql": s}


def _jsonable(rows: list[dict]) -> list[dict]:
    from backend.app.tools.covenant_math import to_jsonable

    return to_jsonable(rows)


def lakehouse_summary() -> dict:
    from deltalake import DeltaTable

    layers = []
    pii_total, inj = 0, 0
    for layer, tables in LAYERS.items():
        out = []
        for name in tables:
            p = delta_path(layer, name)
            try:
                dt = DeltaTable(str(p))
                t = _read(layer, name)
                out.append({"name": name, "version": dt.version(), "row_count": t.num_rows,
                            "path": str(p.relative_to(settings.root)).replace("\\", "/")})
                if name == "silver_document_chunks":
                    if "pii_redactions" in t.column_names:
                        pii_total += int(pc.sum(t["pii_redactions"]).as_py() or 0)
                    if "injection_flagged" in t.column_names:
                        inj = int(pc.sum(pc.cast(t["injection_flagged"], pa.int64())).as_py() or 0)
            except Exception as e:
                out.append({"name": name, "version": None, "row_count": 0, "path": str(p), "error": str(e)[:120]})
        layers.append({"layer": layer, "tables": out})
    if "silver_borrower_master" in LAYERS["silver"]:
        try:  # structured-field masking also counts as redaction
            m = _read("silver", "silver_borrower_master")
            pii_total += sum(len([c for c in m.column_names if MASKED_HINT.search(c)]) for _ in range(m.num_rows))
        except Exception:
            pass
    backend = None
    try:
        backend = json.loads(settings.index_meta_path.read_text()).get("embedding_backend")
    except Exception:
        pass
    return {"layers": layers, "pii_redaction_total": pii_total, "injection_flagged_chunks": inj,
            "embedding_backend": backend}
