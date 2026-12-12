# Databricks notebook source
# MAGIC %md # 04 Mosaic AI Vector Search - Delta Sync index with hybrid retrieval

# COMMAND ----------
dbutils.widgets.text("catalog", "covenantiq_dev")
catalog = dbutils.widgets.get("catalog")
ENDPOINT = "covenantiq_vs_endpoint"
INDEX = f"{catalog}.gold.covenantiq_chunks_index"

# COMMAND ----------
from databricks.vector_search.client import VectorSearchClient

vsc = VectorSearchClient()
if ENDPOINT not in [e["name"] for e in vsc.list_endpoints().get("endpoints", [])]:
    vsc.create_endpoint_and_wait(name=ENDPOINT, endpoint_type="STANDARD")

# COMMAND ----------
index = vsc.create_delta_sync_index_and_wait(
    endpoint_name=ENDPOINT, index_name=INDEX,
    source_table_name=f"{catalog}.silver.silver_document_chunks",   # Change Data Feed enabled in notebook 02
    pipeline_type="TRIGGERED", primary_key="chunk_id", embedding_source_column="text",
    embedding_model_endpoint_name="databricks-bge-large-en",
    columns_to_sync=["doc_id", "section_path", "desk_code", "doc_type", "borrower_id", "page_num", "contains_table"])
index.sync()

# COMMAND ----------
# Hybrid (dense + BM25 keyword) query with a desk entitlement pre-filter
res = index.similarity_search(
    query_text="maximum net leverage ratio equity cure", query_type="HYBRID", num_results=5,
    columns=["chunk_id", "doc_id", "section_path", "text"],
    filters={"desk_code": ["ENERGY_INFRA", "GLOBAL_POLICY"]})
display(res["result"]["data_array"])
