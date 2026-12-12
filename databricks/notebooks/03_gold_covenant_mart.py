# Databricks notebook source
# MAGIC %md # 03 Gold covenant mart - deterministic Decimal math (no LLM arithmetic)

# COMMAND ----------
dbutils.widgets.text("catalog", "covenantiq_dev")
catalog = dbutils.widgets.get("catalog")

# COMMAND ----------
from pyspark.sql import functions as F

fin = spark.table(f"{catalog}.silver.silver_borrower_financials")
rules = spark.table(f"{catalog}.silver.silver_covenant_rules")
master = spark.table(f"{catalog}.silver.silver_borrower_master")

def d(c):  # Decimal(18,6) for exact arithmetic, ROUND_HALF_UP via round()
    return F.col(c).cast("decimal(18,6)")

r = (fin.withColumn("net_debt", d("total_debt_m") - d("cash_m"))
        .withColumn("net_leverage", F.round(F.col("net_debt") / d("ebitda_m"), 2))
        .withColumn("interest_coverage", F.round(d("ebitda_m") / d("cash_interest_m"), 2))
        .withColumn("liquidity", F.round(d("cash_m") + d("undrawn_revolver_m"), 2))
        .withColumn("dscr", F.round((d("ebitda_m") - d("maintenance_capex_m")) / (d("scheduled_principal_m") + d("cash_interest_m")), 2)))

nl = rules.filter(F.col("metric") == "net_leverage")
active = nl.filter((F.col("effective_to").isNull() | (F.col("effective_to") >= "2026-09-30")) &
                   (F.col("effective_from").isNull() | (F.col("effective_from") <= "2026-09-30"))) \
           .select("borrower_id", F.col("threshold").alias("net_leverage_cap"))
step = nl.filter(F.col("effective_from") > "2026-09-30") \
         .select("borrower_id", F.col("threshold").alias("next_stepdown_cap"), F.col("effective_from").alias("next_stepdown_date"))

g = (r.join(master.select("borrower_id", "legal_name", "desk_code", "sector", "smbc_commitment_m", "aml_watchlist_flag"), "borrower_id")
      .join(active, "borrower_id", "left").join(step, "borrower_id", "left")
      .withColumn("net_leverage_headroom", F.round(F.col("net_leverage_cap") - F.col("net_leverage"), 2))
      .withColumn("equity_cure_required_m", F.round(F.greatest(F.lit(0), F.col("net_debt") - F.col("net_leverage_cap") * d("ebitda_m")), 2))
      .withColumn("projected_headroom", F.round(F.col("next_stepdown_cap") - F.col("net_leverage"), 2))
      .withColumn("status", F.when(F.col("aml_watchlist_flag"), "AML_EDD_HOLD")
          .when(F.col("net_leverage_headroom") < 0, "ACTIVE_BREACH")
          .when(F.col("projected_headroom") < 0, "WATCHLIST_STEPDOWN").otherwise("COMPLIANT")))
g.write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(f"{catalog}.gold.gold_borrower_covenant_status")

# COMMAND ----------
roles = [("ANALYST_ENERGY", "ENERGY_INFRA"), ("ANALYST_HEALTHCARE", "HEALTHCARE_LIFE_SCI")] + \
        [(r_, d_) for r_ in ("COMPLIANCE_2LOD", "CREDIT_COMMITTEE_APPROVER")
         for d_ in ("ENERGY_INFRA", "TRANSPORT_SUPPLY", "HEALTHCARE_LIFE_SCI", "TECH_SEMICONDUCTORS")]
roles += [(r_, "GLOBAL_POLICY") for r_ in ("ANALYST_ENERGY", "ANALYST_HEALTHCARE", "COMPLIANCE_2LOD", "CREDIT_COMMITTEE_APPROVER")]
spark.createDataFrame(roles, "role string, desk_code string") \
     .withColumn("can_read", F.lit(True)).withColumn("max_rows_per_query", F.lit(50)) \
     .write.mode("overwrite").saveAsTable(f"{catalog}.gold.gold_rls_desk_entitlements")
display(spark.table(f"{catalog}.gold.gold_borrower_covenant_status").select("borrower_id", "net_leverage", "status"))
