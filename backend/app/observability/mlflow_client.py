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
    uri = settings.mlflow_uri
    if uri.startswith("sqlite:///") and not uri.startswith("sqlite:////") and ":" not in uri[10:12]:
        rel = uri[len("sqlite:///"):]
        uri = "sqlite:///" + str((settings.root / rel).resolve()).replace("\\", "/")
    return uri


def log_eval_run(name: str, params: dict | None = None, metrics: dict | None = None,
                 artifacts: dict[str, Any] | None = None, experiment: str = "covenantiq-evals") -> str | None:
    try:
        import mlflow

        mlflow.set_tracking_uri(_tracking_uri())
        mlflow.set_experiment(experiment)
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
