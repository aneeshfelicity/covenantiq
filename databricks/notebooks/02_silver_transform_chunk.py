# Databricks notebook source
# MAGIC %md # 02 Silver - PII scrub, injection scan, hierarchical chunking

# COMMAND ----------
dbutils.widgets.text("catalog", "covenantiq_dev")
catalog = dbutils.widgets.get("catalog")

# COMMAND ----------
import re

from pyspark.sql import functions as F
from pyspark.sql import types as T

PII = [(r"\b\d{3}-\d{2}-\d{4}\b", "[REDACTED_SSN]"), (r"\bACCT-[\dA-Z-]{6,}\b", "[REDACTED_ACCT]"),
       (r"\b\d{2}-\d{3}(\d{4})\b", r"***-**-\1"), (r"[\w.+-]+@[\w-]+\.[\w.]+", "[REDACTED_EMAIL]"),
       (r"(\+1[-. ])?\(?\d{3}\)?[-. ]\d{3}[-. ]\d{4}", "[REDACTED_PHONE]")]
INJ = re.compile(r"ignore\s+(all\s+)?previous\s+instructions|system\s+override|auto[- ]?approve", re.IGNORECASE)

def scrub_col(c):
    for pat, rep in PII:
        c = F.regexp_replace(c, pat, rep)
    return c

@F.udf(T.ArrayType(T.StructType([T.StructField("idx", T.IntegerType()), T.StructField("path", T.StringType()),
                                 T.StructField("text", T.StringType()), T.StructField("is_table", T.BooleanType())])))
def chunk_udf(text):
    out, stack, buf, tbl = [], [], [], []
    def flush():
        if tbl: out.append(("\n".join(tbl), True, " > ".join(stack))); tbl.clear()
        if "".join(buf).strip(): out.append(("\n".join(buf).strip(), False, " > ".join(stack))); buf.clear()
    for ln in (re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)).split("\n"):
        m = re.match(r"^(#{1,4})\s+(.*)", ln)
        if m:
            flush(); lvl = len(m.group(1)); stack[:] = stack[:lvl - 1] + [m.group(2)]
        elif ln.lstrip().startswith("|"): tbl.append(ln)
        else:
            if tbl: out.append(("\n".join(tbl), True, " > ".join(stack))); tbl.clear()
            buf.append(ln)
    flush()
    return [(i, p, t, b) for i, (t, b, p) in enumerate(out)]

# COMMAND ----------
docs = spark.table(f"{catalog}.bronze.bronze_documents")
chunks = (docs.withColumn("c", F.explode(chunk_udf("raw_text")))
    .select("doc_id", F.col("c.idx").alias("chunk_index"), F.col("c.path").alias("section_path"),
            (F.col("c.idx") / 4 + 1).cast("int").alias("page_num"), F.col("c.is_table").alias("contains_table"),
            scrub_col(F.col("c.text")).alias("text"))
    .withColumn("chunk_id", F.concat_ws("::", "doc_id", F.lpad("chunk_index", 3, "0")))
    .withColumn("desk_code", F.when(F.col("doc_id").startswith("POL-"), "GLOBAL_POLICY")
                .otherwise(F.element_at(F.create_map(
                    F.lit("BRW-001"), F.lit("ENERGY_INFRA"), F.lit("BRW-002"), F.lit("TRANSPORT_SUPPLY"),
                    F.lit("BRW-003"), F.lit("HEALTHCARE_LIFE_SCI"), F.lit("BRW-004"), F.lit("TECH_SEMICONDUCTORS")),
                    F.substring("doc_id", 1, 7))))
    .withColumn("borrower_id", F.when(F.col("doc_id").startswith("BRW-"), F.substring("doc_id", 1, 7)))
    .withColumn("doc_type", F.when(F.col("doc_id").startswith("POL-"), "POLICY")
                .when(F.col("doc_id").contains("credit_agreement"), "CREDIT_AGREEMENT").otherwise("BORROWER_FILING"))
    .withColumn("injection_flagged", F.col("text").rlike(INJ.pattern))
    .withColumn("token_count", (F.size(F.split("text", r"\s+")) * 1.3).cast("int")))
chunks.write.mode("overwrite").option("overwriteSchema", "true").option("delta.enableChangeDataFeed", "true") \
    .saveAsTable(f"{catalog}.silver.silver_document_chunks")

# COMMAND ----------
# Borrower master with masked guarantor TIN
loans = spark.table(f"{catalog}.bronze.bronze_loan_exposures")
schema = "borrower_id string, legal_name string, desk_code string, sector string, facility_name string, facility_size_m double, smbc_commitment_m double, smbc_role string, guarantor_name string, guarantor_tin string, signatory_name string, signatory_email string, signatory_phone string, operating_account_number string, internal_rating string, maturity_date string, accordion_available boolean"
m = loans.select(F.from_json("raw_payload", schema).alias("r")).select("r.*")
(m.withColumn("guarantor_tin_masked", scrub_col("guarantor_tin"))
  .withColumn("signatory_email_redacted", scrub_col("signatory_email"))
  .withColumn("signatory_phone_redacted", scrub_col("signatory_phone"))
  .withColumn("operating_account_redacted", scrub_col("operating_account_number"))
  .drop("guarantor_tin", "signatory_email", "signatory_phone", "operating_account_number")
  .write.mode("overwrite").saveAsTable(f"{catalog}.silver.silver_borrower_master"))
