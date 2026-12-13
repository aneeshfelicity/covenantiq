# Databricks notebook source
# MAGIC %md # 01 Bronze ingest - raw loan feeds (Auto Loader) and credit documents (binaryFile) from a UC Volume
# MAGIC Serverless-compatible (Databricks Free Edition): Auto Loader with `availableNow`, Volume-backed checkpoints.

# COMMAND ----------
dbutils.widgets.text("catalog", "workspace")
dbutils.widgets.text("schema", "covenantiq")
dbutils.widgets.text("volume", "raw")
dbutils.widgets.text("full_refresh", "true")
catalog, schema = dbutils.widgets.get("catalog"), dbutils.widgets.get("schema")
fq = f"{catalog}.{schema}"
vol = f"/Volumes/{catalog}/{schema}/{dbutils.widgets.get('volume')}"
full_refresh = dbutils.widgets.get("full_refresh").lower() == "true"

# COMMAND ----------
from pyspark.sql import functions as F

spark.sql(f"CREATE SCHEMA IF NOT EXISTS {fq}")
if full_refresh:  # idempotent demo rebuild: drop bronze tables + Auto Loader state
    for t in ("bronze_loan_exposures", "bronze_borrower_financials", "bronze_documents"):
        spark.sql(f"DROP TABLE IF EXISTS {fq}.{t}")
    for d in ("_checkpoints", "_schemas"):
        try:
            dbutils.fs.rm(f"{vol}/{d}", True)
        except Exception as e:  # noqa: BLE001 - absent on first run
            print(f"skip rm {d}: {e}")


def ingest_json(name: str, file_name: str, extra: list[str]) -> None:
    src = (spark.readStream.format("cloudFiles").option("cloudFiles.format", "json")
           .option("cloudFiles.inferColumnTypes", "true")  # keep booleans/numbers typed (not strings)
           .option("cloudFiles.schemaLocation", f"{vol}/_schemas/{name}")
           .option("multiLine", "true").option("pathGlobFilter", file_name).load(f"{vol}/feeds"))
    cols = [c for c in src.columns if c != "_rescued_data"]
    out = src.select(*extra, F.to_json(F.struct(*cols)).alias("raw_payload"),
                     F.col("_metadata.file_name").alias("source_file"),
                     F.date_format(F.current_timestamp(), "yyyy-MM-dd'T'HH:mm:ssXXX").alias("ingested_at"))
    q = (out.writeStream.option("checkpointLocation", f"{vol}/_checkpoints/{name}")
         .trigger(availableNow=True).toTable(f"{fq}.{name}"))
    q.awaitTermination()


ingest_json("bronze_loan_exposures", "loan_exposures.json", ["borrower_id"])
ingest_json("bronze_borrower_financials", "borrower_financials.json", ["borrower_id", "fiscal_period"])

# COMMAND ----------
docs = (spark.read.format("binaryFile").option("pathGlobFilter", "*.md").load(f"{vol}/docs")
        .select(F.regexp_extract("path", r"([^/]+)\.md$", 1).alias("doc_id"),
                F.regexp_extract("path", r"([^/]+\.md)$", 1).alias("filename"),
                F.col("content").cast("string").alias("raw_text"), F.col("length").alias("size_bytes"),
                F.sha2(F.col("content"), 256).alias("content_hash"),
                F.date_format(F.current_timestamp(), "yyyy-MM-dd'T'HH:mm:ssXXX").alias("ingested_at")))
docs.write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(f"{fq}.bronze_documents")

for t in ("bronze_loan_exposures", "bronze_borrower_financials", "bronze_documents"):
    print(t, spark.table(f"{fq}.{t}").count())
