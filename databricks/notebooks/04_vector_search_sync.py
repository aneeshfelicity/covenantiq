# Databricks notebook source
# MAGIC %md # 04 Mosaic AI Vector Search - Delta Sync index over silver chunks (Databricks-managed embeddings)
# MAGIC Uses the preinstalled `databricks-sdk` (no `%pip` needed on serverless). The app queries this index with a
# MAGIC mandatory desk pre-filter, then fuses with BM25 (RRF) and reranks locally.

# COMMAND ----------
dbutils.widgets.text("catalog", "workspace")
dbutils.widgets.text("schema", "covenantiq")
dbutils.widgets.text("endpoint", "covenantiq_vs_endpoint")
dbutils.widgets.text("embedding_endpoint", "databricks-gte-large-en")
catalog, schema = dbutils.widgets.get("catalog"), dbutils.widgets.get("schema")
ENDPOINT = dbutils.widgets.get("endpoint")
EMBED = dbutils.widgets.get("embedding_endpoint")
SOURCE = f"{catalog}.{schema}.silver_document_chunks"   # Change Data Feed enabled in notebook 02
INDEX = f"{catalog}.{schema}.silver_document_chunks_index"

# COMMAND ----------
import time

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.vectorsearch import (
    DeltaSyncVectorIndexSpecRequest,
    EmbeddingSourceColumn,
    EndpointType,
    PipelineType,
    VectorIndexType,
)

w = WorkspaceClient()
if ENDPOINT not in [e.name for e in w.vector_search_endpoints.list_endpoints()]:
    w.vector_search_endpoints.create_endpoint_and_wait(name=ENDPOINT, endpoint_type=EndpointType.STANDARD)
print("endpoint", ENDPOINT, w.vector_search_endpoints.get_endpoint(ENDPOINT).endpoint_status.state)

# COMMAND ----------
existing = [i.name for i in w.vector_search_indexes.list_indexes(endpoint_name=ENDPOINT)]
if INDEX not in existing:
    w.vector_search_indexes.create_index(
        name=INDEX, endpoint_name=ENDPOINT, primary_key="chunk_id", index_type=VectorIndexType.DELTA_SYNC,
        delta_sync_index_spec=DeltaSyncVectorIndexSpecRequest(
            source_table=SOURCE, pipeline_type=PipelineType.TRIGGERED,
            embedding_source_columns=[EmbeddingSourceColumn(name="text", embedding_model_endpoint_name=EMBED)],
            columns_to_sync=["chunk_id", "text", "doc_id", "section_path", "desk_code", "doc_type", "borrower_id",
                             "page_num"]))
else:
    for _ in range(60):  # a sync can only be triggered once the index is ready
        if w.vector_search_indexes.get_index(INDEX).status.ready:
            break
        time.sleep(10)
    w.vector_search_indexes.sync_index(INDEX)

# A brand-new endpoint can take ~25 min to provision on Free Edition before the first index snapshot exists.
for _ in range(270):
    st = w.vector_search_indexes.get_index(INDEX).status
    if st.ready and (st.indexed_row_count or 0) > 0:
        break
    time.sleep(10)
print("index", INDEX, "ready:", st.ready, "rows:", st.indexed_row_count, st.message)
if not st.ready:
    raise RuntimeError(f"Vector index {INDEX} not ready after 45 min: {st.detailed_state} {st.message}")

# COMMAND ----------
# Hybrid (dense + keyword) query with a desk entitlement pre-filter (what the app does per persona)
res = w.vector_search_indexes.query_index(
    index_name=INDEX, columns=["chunk_id", "doc_id", "section_path"], query_text="maximum net leverage ratio equity cure",
    query_type="HYBRID", num_results=5, filters_json='{"desk_code": ["ENERGY_INFRA", "GLOBAL_POLICY"]}')
display(spark.createDataFrame([tuple(r[:3]) for r in res.result.data_array], "chunk_id string, doc_id string, section string"))
