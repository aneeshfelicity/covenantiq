PY ?= .venv/Scripts/python
.PHONY: seed dev api mcp mlflow web test eval ab gate lint
seed:
	$(PY) -m pipelines.seed
api:
	$(PY) -m uvicorn backend.app.main:app --port 8000 --reload
mcp:
	$(PY) -m mcp_server.server
mlflow:
	$(PY) -m mlflow ui --backend-store-uri sqlite:///data/mlflow.db --port 5000
web:
	cd frontend && npm run dev
dev:
	$(MAKE) -j4 api mcp mlflow web
test:
	LLM_MODE=mock EMBEDDINGS=hash $(PY) -m pytest -q
eval:
	LLM_MODE=mock $(PY) -m evals.runner --suite all
ab:
	LLM_MODE=mock $(PY) -m evals.ab_harness --experiment retrieval
gate:
	$(PY) -m evals.gate
lint:
	$(PY) -m ruff check .
