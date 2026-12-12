# Databricks deployment (reference)

Production-style equivalents of the local pipeline. Synthetic data; independent portfolio prototype, not affiliated with SMBC.

- `databricks.yml` - Asset Bundle with `dev`, `staging`, `prod` targets (`databricks bundle deploy -t dev`).
- `sql/unity_catalog_governance.sql` - catalog/schemas, row filters (desk RLS), column masks (TIN, signatory contact), grants.
- `notebooks/01..05` - Bronze (Auto Loader) -> Silver (PII scrub, chunk) -> Gold (Decimal covenant mart) -> Mosaic AI Vector Search (hybrid) -> MLflow GenAI eval.

Local mapping: Delta tables under `data/delta`, Qdrant + BM25 replace Vector Search, `backend/app/tools/covenant_math.py` is the reference math.
