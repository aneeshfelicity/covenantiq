# Databricks notebook source
# MAGIC %md # 01 Bronze ingest - raw loan feeds and credit documents (Auto Loader)

# COMMAND ----------
dbutils.widgets.text("catalog", "covenantiq_dev")
catalog = dbutils.widgets.get("catalog")
vol = f"/Volumes/{catalog}/bronze/raw"

# COMMAND ----------
from pyspark.sql import functions as F


def ingest_json(name: str, path: str):
    (spark.readStream.format("cloudFiles").option("cloudFiles.format", "json")
        .option("cloudFiles.schemaLocation", f"{vol}/_schemas/{name}")
        .option("multiLine", "true").load(path)
        .withColumn("raw_payload", F.to_json(F.struct("*")))
        .select("borrower_id", "raw_payload")
        .withColumn("source_file", F.col("_metadata.file_path")).withColumn("ingested_at", F.current_timestamp())
        .writeStream.option("checkpointLocation", f"{vol}/_checkpoints/{name}")
        .trigger(availableNow=True).toTable(f"{catalog}.bronze.{name}"))

ingest_json("bronze_loan_exposures", f"{vol}/feeds/loan_exposures.json")
ingest_json("bronze_borrower_financials", f"{vol}/feeds/borrower_financials.json")

# COMMAND ----------
docs = (spark.read.format("binaryFile").option("pathGlobFilter", "*.md").load(f"{vol}/docs")
        .select(F.regexp_extract("path", r"([^/]+)\.md$", 1).alias("doc_id"),
                F.regexp_extract("path", r"([^/]+\.md)$", 1).alias("filename"),
                F.col("content").cast("string").alias("raw_text"), F.col("length").alias("size_bytes"),
                F.sha2(F.col("content").cast("string"), 256).alias("content_hash"),
                F.current_timestamp().alias("ingested_at")))
docs.write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(f"{catalog}.bronze.bronze_documents")
