# Databricks notebook source
# MAGIC %md # 02 Silver - PII scrub, injection scan, hierarchical chunking
# MAGIC Runs the SAME pure-Python transforms as the local pipeline (`pipelines/medallion_core.py`, synced by the bundle),
# MAGIC so Databricks and local Delta tables are row-for-row identical.

# COMMAND ----------
dbutils.widgets.text("catalog", "workspace")
dbutils.widgets.text("schema", "covenantiq")
dbutils.widgets.text("volume", "raw")
dbutils.widgets.text("repo_root", "")
catalog, schema = dbutils.widgets.get("catalog"), dbutils.widgets.get("schema")
fq = f"{catalog}.{schema}"
vol = f"/Volumes/{catalog}/{schema}/{dbutils.widgets.get('volume')}"

import sys

root = dbutils.widgets.get("repo_root")
root = root if root.startswith("/Workspace") else "/Workspace" + root
if root not in sys.path:
    sys.path.append(root)  # append (not prepend): never shadow installed `databricks.*` packages

# COMMAND ----------
import json

from pipelines.databricks_io import collect_dicts, write_rows
from pipelines.medallion_core import silver_chunks, silver_financials, silver_master

loans = {json.loads(r["raw_payload"])["borrower_id"]: json.loads(r["raw_payload"])
         for r in collect_dicts(spark, f"{fq}.bronze_loan_exposures")}
fins = [json.loads(r["raw_payload"]) for r in collect_dicts(spark, f"{fq}.bronze_borrower_financials")]
bdocs = sorted(collect_dicts(spark, f"{fq}.bronze_documents"), key=lambda d: d["doc_id"])
with open(f"{vol}/feeds/covenant_rules.json", encoding="utf-8") as f:
    rules = json.load(f)
with open(f"{vol}/feeds/aml_watchlist.json", encoding="utf-8") as f:
    watch = json.load(f)

# COMMAND ----------
chunks = silver_chunks(bdocs, loans)
# Re-created (not overwritten) so stale UC row filters / masks from a previous run never block the write;
# notebook 03 re-applies governance. Chunks are overwritten in place to keep the Vector Search source table id.
spark.sql(f"DROP TABLE IF EXISTS {fq}.silver_borrower_master")
counts = {
    "silver_document_chunks": write_rows(spark, chunks, f"{fq}.silver_document_chunks", cdf=True),
    "silver_borrower_master": write_rows(spark, silver_master(loans, bdocs, watch), f"{fq}.silver_borrower_master"),
    "silver_borrower_financials": write_rows(spark, silver_financials(fins), f"{fq}.silver_borrower_financials"),
    "silver_covenant_rules": write_rows(spark, rules, f"{fq}.silver_covenant_rules"),
}
print(counts, "pii_redactions:", sum(c["pii_redactions"] for c in chunks),
      "injection_flagged:", sum(1 for c in chunks if c["injection_flagged"]))
