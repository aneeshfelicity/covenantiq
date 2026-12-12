#!/usr/bin/env bash
set -e
cd "$(dirname "$0")/.."
PY=${PY:-python}
trap 'kill 0' EXIT
$PY -m uvicorn backend.app.main:app --port 8000 &
$PY -m mcp_server.server &
$PY -m mlflow ui --backend-store-uri sqlite:///data/mlflow.db --port 5000 &
(cd frontend && npm run dev) &
wait
