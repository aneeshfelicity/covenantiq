"""Read-only, RLS-bound DuckDB access to the Delta lakehouse.

Security model: unauthorized rows never enter the per-request DuckDB connection - each Arrow table is filtered to the
caller's desks in Python *before* registration, external file access is disabled, and only single SELECT/WITH
statements are accepted, wrapped in an outer LIMIT <= 50.

LAKEHOUSE_BACKEND=databricks reads the same tables from Unity Catalog through a SQL warehouse. Analyst SQL then runs on
the warehouse behind the same guard plus a stricter allowlist (no qualified names, allowlisted functions/tables only),
and every table it can reach is an RLS-filtered CTE built in app code (on top of the UC row filter / column masks).
"""
from __future__ import annotations

import json
import re
import threading
import time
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

_cache: dict[str, tuple[Any, pa.Table]] = {}
_lock = threading.Lock()


def _databricks() -> bool:
    return settings.lakehouse_backend == "databricks"


class SQLGuardError(ValueError):
    pass


def _read(layer: str, table: str) -> pa.Table:
    if _databricks():
        return _read_databricks(layer, table)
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


def _read_databricks(layer: str, table: str) -> pa.Table:
    from backend.app.tools import databricks_sql as dbx

    if layer not in LAYERS or table not in LAYERS[layer]:
        raise KeyError(f"{layer}.{table}")
    key = f"databricks:{table}"
    with _lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < settings.databricks_cache_ttl_s:
            return hit[1]
    t = dbx.read_table(table)  # outside the lock: a cold warehouse can take a while to answer
    with _lock:
        _cache[key] = (time.monotonic(), t)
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
    if _databricks():
        return _query_databricks(user, s, n)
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


# ------------------------------------------------------------------ Databricks SQL path
_DBX_ALLOWED_FUNCS = {
    "count", "sum", "avg", "mean", "min", "max", "round", "bround", "abs", "coalesce", "nullif", "ifnull", "nvl", "if",
    "upper", "lower", "initcap", "trim", "ltrim", "rtrim", "length", "char_length", "concat", "concat_ws", "substring",
    "substr", "left", "right", "replace", "lpad", "rpad", "instr", "locate", "cast", "try_cast", "date_format",
    "to_date", "year", "month", "day", "quarter", "datediff", "greatest", "least", "floor", "ceil", "ceiling", "sqrt",
    "power", "pow", "ln", "log", "log10", "exp", "mod", "sign", "percentile", "percentile_approx", "median", "stddev",
    "stddev_pop", "stddev_samp", "variance", "first", "last", "any_value", "bool_or", "bool_and", "count_if",
    "row_number", "rank", "dense_rank", "percent_rank", "ntile", "lag", "lead", "contains", "startswith", "endswith",
}
_SQL_KEYWORDS_BEFORE_PAREN = {
    "in", "exists", "over", "as", "and", "or", "not", "on", "when", "then", "else", "select", "from", "join", "where",
    "filter", "group", "having", "using", "distinct", "all", "any", "union", "except", "intersect", "between", "like",
    "is", "by",
}
_DBX_FORBIDDEN_NAMES = re.compile(
    r"\b(workspace|covenantiq|samples|system|hive_metastore|information_schema|main|default|identifier|lateral|"
    r"stream|table_changes|read_files|reflect|java_method|secret|http_request|ai_\w+|vector_search|current_user|"
    r"session_user|user)\b", re.IGNORECASE)


def guard_sql_databricks(sql: str) -> str:
    """Extra allowlist checks for SQL that executes on the warehouse (applied after `guard_sql`)."""
    s = guard_sql(sql)
    stripped = re.sub(r"'(?:[^']|'')*'", "''", s)
    if '"' in stripped or "`" in stripped or "\\" in stripped:
        raise SQLGuardError("Quoted identifiers are not allowed.")
    if re.search(r"\b[a-z_]\w*\s*\.\s*[a-z_]\w*\s*\.\s*[a-z_]\w*", stripped, re.IGNORECASE):
        raise SQLGuardError("Qualified table names are not allowed; use the governed table names.")
    if _DBX_FORBIDDEN_NAMES.search(stripped):
        raise SQLGuardError("Query references a forbidden catalog, schema or function.")
    for fn in re.findall(r"\b([a-z_]\w*)\s*\(", stripped, re.IGNORECASE):
        if fn.lower() not in _DBX_ALLOWED_FUNCS and fn.lower() not in _SQL_KEYWORDS_BEFORE_PAREN:
            raise SQLGuardError(f"Function '{fn}' is not allowed.")
    ctes = {c.lower() for c in re.findall(r"\b([a-z_]\w*)\s+as\s*\(", stripped, re.IGNORECASE)}
    governed = {t.lower() for t in QUERYABLE} | {a.lower() for a in VIEW_ALIASES}
    if ctes & governed:
        raise SQLGuardError("CTE names may not shadow governed tables.")
    for m in re.finditer(r"\b(from|join)\s+([a-z_]\w*)(\s*\.)?", stripped, re.IGNORECASE):
        name = m.group(2).lower()
        if m.group(3) or name not in governed | ctes:
            raise SQLGuardError(f"Unknown or non-governed table '{m.group(2)}'.")
    if re.search(r"\bfrom\s+[a-z_]\w*(\s+(as\s+)?[a-z_]\w*)?\s*,", stripped, re.IGNORECASE):
        raise SQLGuardError("Comma joins are not allowed; use explicit JOIN.")
    return s


def _rls_ctes(user: Any) -> tuple[str, dict]:
    """One RLS-filtered CTE per governed table (only safe columns, only the caller's desks / borrowers)."""
    from backend.app.tools import databricks_sql as dbx

    scope = scope_desks(user)
    bids = sorted(b for b, d in _borrower_desk().items() if d in scope)
    params: dict[str, Any] = {f"d{i}": d for i, d in enumerate(scope)}
    params.update({f"b{i}": b for i, b in enumerate(bids)})
    desk_in = ", ".join(f":d{i}" for i in range(len(scope)))
    bid_in = ", ".join(f":b{i}" for i in range(len(bids)))
    parts = []
    for name in QUERYABLE:
        layer = "silver" if name.startswith("silver") else "gold"
        cols = [c for c in _read(layer, name).column_names if not WITHHELD.match(c)]
        if "desk_code" in cols:
            where = f"desk_code IN ({desk_in})"
        elif "borrower_id" in cols:
            where = f"borrower_id IN ({bid_in})" if bids else "FALSE"
        else:
            continue  # no RLS key -> not exposed
        sel = ", ".join(f"`{c}`" for c in cols)
        parts.append(f"{name} AS (SELECT {sel} FROM {dbx.fq(name)} WHERE {where})")
    for alias, base in VIEW_ALIASES.items():
        parts.append(f"{alias} AS (SELECT * FROM {base})")
    return "WITH " + ",\n".join(parts), params


def _query_databricks(user: Any, s: str, n: int) -> dict:
    from backend.app.tools import databricks_sql as dbx

    s = guard_sql_databricks(s)
    ctes, params = _rls_ctes(user)
    cols, rows = dbx.execute(f"{ctes}\nSELECT * FROM ({s}) AS _q LIMIT {int(n)}", params,
                             timeout_s=settings.databricks_query_timeout_s)
    out = [dict(zip(cols, r)) for r in rows][:n]
    return {"columns": cols, "rows": _jsonable(out), "row_count": len(out), "rls_applied": True, "row_cap": ROW_CAP,
            "sql": s, "backend": "databricks"}


def _jsonable(rows: list[dict]) -> list[dict]:
    from backend.app.tools.covenant_math import to_jsonable

    return to_jsonable(rows)


def lakehouse_summary() -> dict:
    if _databricks():
        return _summary_databricks()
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


def _summary_databricks() -> dict:
    from backend.app.tools import databricks_sql as dbx

    layers, pii_total, inj = [], 0, 0
    for layer, tables in LAYERS.items():
        out = []
        for name in tables:
            try:
                t = _read(layer, name)
                out.append({"name": name, "version": None, "row_count": t.num_rows, "path": dbx.fq(name).replace("`", "")})
                if name == "silver_document_chunks":
                    if "pii_redactions" in t.column_names:
                        pii_total += int(pc.sum(t["pii_redactions"]).as_py() or 0)
                    if "injection_flagged" in t.column_names:
                        inj = int(pc.sum(pc.cast(t["injection_flagged"], pa.int64())).as_py() or 0)
                if name == "silver_borrower_master":
                    pii_total += t.num_rows * len([c for c in t.column_names if MASKED_HINT.search(c)])
            except Exception as e:  # noqa: BLE001
                out.append({"name": name, "version": None, "row_count": 0, "path": name, "error": str(e)[:120]})
        layers.append({"layer": layer, "tables": out})
    backend = (f"databricks:{settings.databricks_embedding_endpoint}" if settings.vector_backend == "databricks"
               else None)
    return {"layers": layers, "pii_redaction_total": pii_total, "injection_flagged_chunks": inj,
            "embedding_backend": backend, "backend": "databricks"}
