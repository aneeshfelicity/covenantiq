# Databricks notebook source
# MAGIC %md # 03 Gold covenant mart - deterministic Decimal math (no LLM arithmetic) + Unity Catalog governance
# MAGIC Covenant math comes from `backend/app/tools/covenant_math.py` (synced by the bundle), identical to local.

# COMMAND ----------
dbutils.widgets.text("catalog", "workspace")
dbutils.widgets.text("schema", "covenantiq")
dbutils.widgets.text("repo_root", "")
dbutils.widgets.text("apply_governance", "true")
catalog, schema = dbutils.widgets.get("catalog"), dbutils.widgets.get("schema")
fq = f"{catalog}.{schema}"

import sys

root = dbutils.widgets.get("repo_root")
root = root if root.startswith("/Workspace") else "/Workspace" + root
if root not in sys.path:
    sys.path.append(root)

# COMMAND ----------
from pipelines.databricks_io import collect_dicts, write_rows
from pipelines.medallion_core import gold_entitlement_rows, gold_status_rows

master = {r["borrower_id"]: r for r in collect_dicts(spark, f"{fq}.silver_borrower_master")}
fins = {r["borrower_id"]: r for r in collect_dicts(spark, f"{fq}.silver_borrower_financials")}
rules = collect_dicts(spark, f"{fq}.silver_covenant_rules")
rows = gold_status_rows(master, fins, rules)
spark.sql(f"DROP TABLE IF EXISTS {fq}.gold_borrower_covenant_status")  # drops any stale row filter with it
write_rows(spark, rows, f"{fq}.gold_borrower_covenant_status")
write_rows(spark, gold_entitlement_rows(), f"{fq}.gold_rls_desk_entitlements")
display(spark.table(f"{fq}.gold_borrower_covenant_status")
        .select("borrower_id", "net_leverage", "net_leverage_cap", "equity_cure_required_m", "status"))

# COMMAND ----------
# MAGIC %md ## Unity Catalog row filter (desk RLS) + column masks (TIN / signatory contact)
# MAGIC Workspace groups: `covenantiq_platform` (pipeline + app service identity; the app re-applies persona RLS in code),
# MAGIC `covenantiq_all_desks`, `covenantiq_analyst_energy`, `covenantiq_analyst_healthcare`, `covenantiq_pii_readers`.

# COMMAND ----------
if dbutils.widgets.get("apply_governance").lower() == "true":
    spark.sql(f"""
    CREATE OR REPLACE FUNCTION {fq}.desk_row_filter(desk_code STRING)
    RETURNS BOOLEAN
    COMMENT 'CovenantIQ desk RLS: platform/all-desk groups see all, analysts see their desk + GLOBAL_POLICY'
    RETURN is_member('covenantiq_platform') OR is_member('covenantiq_all_desks')
      OR desk_code = 'GLOBAL_POLICY'
      OR (is_member('covenantiq_analyst_energy') AND desk_code = 'ENERGY_INFRA')
      OR (is_member('covenantiq_analyst_healthcare') AND desk_code = 'HEALTHCARE_LIFE_SCI')""")
    spark.sql(f"""
    CREATE OR REPLACE FUNCTION {fq}.mask_tin(tin STRING)
    RETURNS STRING
    RETURN CASE WHEN is_member('covenantiq_pii_readers') THEN tin
                ELSE CONCAT('***-**-', RIGHT(REGEXP_REPLACE(tin, '[^0-9]', ''), 4)) END""")
    spark.sql(f"""
    CREATE OR REPLACE FUNCTION {fq}.mask_contact(v STRING)
    RETURNS STRING
    RETURN CASE WHEN is_member('covenantiq_pii_readers') OR v LIKE '[REDACTED%' THEN v ELSE '[REDACTED]' END""")
    for t in ("silver_borrower_master", "gold_borrower_covenant_status"):
        spark.sql(f"ALTER TABLE {fq}.{t} SET ROW FILTER {fq}.desk_row_filter ON (desk_code)")
    spark.sql(f"ALTER TABLE {fq}.silver_borrower_master ALTER COLUMN guarantor_tin_masked SET MASK {fq}.mask_tin")
    for c in ("signatory_email_redacted", "signatory_phone_redacted"):
        spark.sql(f"ALTER TABLE {fq}.silver_borrower_master ALTER COLUMN {c} SET MASK {fq}.mask_contact")
    print("row filter + column masks applied")
