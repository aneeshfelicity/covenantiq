"""Safe MLflow logging (no-op on any failure)."""
from __future__ import annotations

import json
import logging
import os
import tempfile
from typing import Any

from backend.app.config import settings

log = logging.getLogger("covenantiq.mlflow")


def _tracking_uri() -> str:
    if settings.mlflow_tracking_uri:  # e.g. "databricks" -> workspace-hosted MLflow
        return settings.mlflow_tracking_uri
    uri = settings.mlflow_uri
    if uri.startswith("sqlite:///") and not uri.startswith("sqlite:////") and ":" not in uri[10:12]:
        rel = uri[len("sqlite:///"):]
        uri = "sqlite:///" + str((settings.root / rel).resolve()).replace("\\", "/")
    return uri


def _databricks_env() -> None:
    """MLflow's Databricks auth reads env vars; export them from settings for this process only."""
    if settings.databricks_host:
        os.environ.setdefault("DATABRICKS_HOST", settings.databricks_host)
    tok = settings.databricks_token.get_secret_value()
    if tok:
        os.environ.setdefault("DATABRICKS_TOKEN", tok)


def experiment_name(default: str = "covenantiq-evals") -> str:
    """Local experiments are flat names; Databricks experiments live under /Users/<current user>/."""
    if settings.mlflow_experiment:
        return settings.mlflow_experiment
    if _tracking_uri() != "databricks":
        return default
    import httpx

    _databricks_env()
    host = os.environ["DATABRICKS_HOST"].rstrip("/")
    host = host if host.startswith("http") else "https://" + host
    r = httpx.get(f"{host}/api/2.0/preview/scim/v2/Me", timeout=15,
                  headers={"Authorization": f"Bearer {os.environ['DATABRICKS_TOKEN']}"})
    r.raise_for_status()
    return f"/Users/{r.json()['userName']}/{default}"


def log_eval_run(name: str, params: dict | None = None, metrics: dict | None = None,
                 artifacts: dict[str, Any] | None = None, experiment: str = "covenantiq-evals") -> str | None:
    try:
        import mlflow

        uri = _tracking_uri()
        if uri == "databricks":
            _databricks_env()
        mlflow.set_tracking_uri(uri)
        mlflow.set_experiment(experiment_name(experiment))
        with mlflow.start_run(run_name=name) as run:
            if params:
                mlflow.log_params({k: (v if isinstance(v, (int, float, str, bool)) else json.dumps(v, default=str))
                                   for k, v in params.items()})
            if metrics:
                mlflow.log_metrics({k: float(v) for k, v in metrics.items() if isinstance(v, (int, float))})
            for fname, content in (artifacts or {}).items():
                with tempfile.TemporaryDirectory() as td:
                    p = os.path.join(td, fname)
                    with open(p, "w", encoding="utf-8") as f:
                        f.write(content if isinstance(content, str) else json.dumps(content, indent=2, default=str))
                    mlflow.log_artifact(p)
            return run.info.run_id
    except Exception as e:
        log.warning("MLflow logging skipped: %s", e)
        return None
