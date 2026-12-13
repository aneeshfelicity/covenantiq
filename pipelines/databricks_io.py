"""Tiny Spark I/O helpers for the Databricks notebooks (Spark is imported lazily; nothing here runs locally)."""
from __future__ import annotations

import re

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*){0,2}$")


def _ddl_type(t) -> str:
    import pyarrow as pa

    if pa.types.is_boolean(t):
        return "BOOLEAN"
    if pa.types.is_integer(t):
        return "BIGINT"
    if pa.types.is_floating(t):
        return "DOUBLE"
    return "STRING"


def spark_schema(rows: list[dict]) -> tuple[list[str], str]:
    """Infer a deterministic Spark DDL schema with pyarrow (int+float -> DOUBLE, all-null -> STRING)."""
    import pyarrow as pa

    t = pa.Table.from_pylist(rows)
    names = t.column_names
    return names, ", ".join(f"`{f.name}` {_ddl_type(f.type)}" for f in t.schema)


def write_rows(spark, rows: list[dict], table: str, cdf: bool = False) -> int:
    """Overwrite a UC Delta table from a list of dicts (small, driver-side data)."""
    if not _IDENT.match(table):
        raise ValueError(f"bad table name {table!r}")
    names, ddl = spark_schema(rows)
    df = spark.createDataFrame([tuple(r.get(n) for n in names) for r in rows], ddl)
    w = df.write.mode("overwrite").option("overwriteSchema", "true")
    if cdf:
        w = w.option("delta.enableChangeDataFeed", "true")
    w.saveAsTable(table)
    return len(rows)


def collect_dicts(spark, table: str) -> list[dict]:
    if not _IDENT.match(table):
        raise ValueError(f"bad table name {table!r}")
    return [r.asDict() for r in spark.table(table).collect()]
