# Databricks deployment (runs on Databricks Free Edition)

Synthetic data; independent portfolio prototype, not affiliated with SMBC. Everything here is serverless-only, so it
runs on Databricks Free Edition (AWS) as well as on a paid workspace.

## What runs on Databricks

| Piece | Where | Notes |
|---|---|---|
| Raw feeds + 12 Markdown docs | UC Volume `workspace.covenantiq.raw` (`feeds/`, `docs/`) | uploaded from `data/raw/` |
| Bronze | `01_bronze_ingest.py` | Auto Loader (`availableNow`, typed JSON inference) for feeds, `binaryFile` for docs |
| Silver | `02_silver_transform_chunk.py` | chunk, injection scan, PII scrub; CDF on `silver_document_chunks` |
| Gold | `03_gold_covenant_mart.py` | Decimal covenant math from `covenant_math.py` |
| UC governance | `03_gold_covenant_mart.py` (last cell) | row filter `desk_row_filter` on `silver_borrower_master` + `gold_borrower_covenant_status`; masks `mask_tin` / `mask_contact` on master |
| Vector Search | `04_vector_search_sync.py` | endpoint `covenantiq_vs_endpoint`, Delta Sync index `workspace.covenantiq.silver_document_chunks_index`, managed embeddings `databricks-gte-large-en` |
| Job | `covenantiq-medallion-<target>` | 4 serverless notebook tasks; daily schedule deployed **paused** |
| MLflow | `/Users/<you>/covenantiq-evals` | `python -m evals.runner` with `MLFLOW_TRACKING_URI=databricks` |

The notebooks import the same pure-Python modules as the local pipeline (`pipelines/medallion_core.py`, chunker,
scanner, scrubber, `backend/app/tools/covenant_math.py`). The bundle `sync.paths` uploads them, so the Databricks
tables match the local Delta tables row for row. This was checked for chunks, master, financials, rules and gold.

## Deploy and run

```bash
# Databricks CLI >= 0.250 (standalone binary); auth from env, never from a committed file
export DATABRICKS_HOST=... DATABRICKS_TOKEN=...
databricks schemas create covenantiq workspace
databricks volumes create workspace covenantiq raw MANAGED
databricks fs cp -r data/raw/feeds dbfs:/Volumes/workspace/covenantiq/raw/feeds
databricks fs cp -r data/raw/docs  dbfs:/Volumes/workspace/covenantiq/raw/docs
for g in covenantiq_platform covenantiq_all_desks covenantiq_analyst_energy covenantiq_analyst_healthcare covenantiq_pii_readers; do
  databricks groups create --display-name $g; done   # then add the app/pipeline identity to covenantiq_platform
cd databricks && databricks bundle validate && databricks bundle deploy && databricks bundle run covenantiq_medallion
```

Then point the app at it (`.env`): `LAKEHOUSE_BACKEND=databricks`, `VECTOR_BACKEND=databricks`,
`DATABRICKS_WAREHOUSE_ID=<id>`, `DATABRICKS_CATALOG=workspace`, `DATABRICKS_SCHEMA=covenantiq`, and optionally
`MLFLOW_TRACKING_URI=databricks`. To switch back to local, set the two backends to `local` / `qdrant`.

## How the app uses it

- **SQL** (`backend/app/tools/databricks_sql.py`): `databricks-sql-connector` to the SQL warehouse. Only allowlisted
  tables can be read, each statement has a `STATEMENT_TIMEOUT` plus a client cancel timer, and tables are cached
  for 300s by default.
- **Analyst SQL** (`lakehouse_sql.query`): runs the local guard first (single read-only SELECT, no comments, no
  bronze/raw), then a stricter warehouse allowlist: no qualified or quoted names, no catalog or schema names,
  allowlisted functions and governed tables only, no comma joins. The query then runs inside RLS CTEs built in
  app code: each governed name becomes `SELECT <non-raw cols> FROM uc_table WHERE desk_code IN (:caller desks)`.
  Results are capped with `LIMIT <= 50`.
- **Defence in depth**: the UC row filter and masks govern direct workspace access. The app connects as a
  platform identity in `covenantiq_platform`, so persona RLS is enforced in app code (`rls.py`) on every path.
  Unauthorized and missing borrowers return the same 404.
- **Retrieval** (`backend/app/rag/databricks_vs.py`): the dense leg is a Vector Search ANN query with a mandatory
  `desk_code` filter. Each hit is checked again against the caller's scope. BM25, RRF fusion and the cross-encoder
  rerank stay in-process. If Vector Search fails, retrieval falls back to BM25 only. This fallback is reported in
  `/rag/debug` as `dense_error`.

## Free Edition notes and limits

- Serverless only: the bundle has no cluster specs, and notebook tasks run on serverless compute. Cluster specs
  such as `i3.xlarge` are rejected.
- Catalog `workspace` is the default and can't be renamed, so the medallion layers are table prefixes in one schema
  (`bronze_*`, `silver_*`, `gold_*`) instead of three schemas.
- Free Edition has no account console, so the groups are workspace-local. The functions use `is_member()`, and
  `is_account_group_member()` returns false for these groups. Membership changes reach `is_member()` only after a
  cache delay of several minutes.
- Verified enforcement: with the identity removed from `covenantiq_platform`, it saw 0 of 4 gold rows (the
  gold table has no `GLOBAL_POLICY` rows). With the identity re-added, it saw all 4. Each change took about 10
  minutes to reach `is_member()`.
- The row filter is not applied to `silver_document_chunks`, because Vector Search rejects such a source. A probe
  index on a row-filtered copy failed with: `Table ... cannot have both row/column security and online materialized
  views`. Chunk access is enforced instead by the index's mandatory desk filter plus the app's scope check.
- On a new endpoint, the first Vector Search index took about 25 minutes to provision on Free Edition. After that,
  triggered syncs are quick.
- The first query after the Serverless Starter Warehouse auto-stops takes about 10 s while it starts. The app
  allows 30 s (`DATABRICKS_QUERY_TIMEOUT_S`).
- Notebook `05_agent_eval_mlflow.py` is a reference only and isn't in the job. The real eval suite runs from the
  repo and logs to the workspace MLflow.
