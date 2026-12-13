import os
import sys
from pathlib import Path

# Tests stay offline regardless of the developer's .env (process env beats .env in pydantic-settings).
# The opt-in Databricks integration test flips these per-test via monkeypatch.
os.environ["LAKEHOUSE_BACKEND"] = "local"
os.environ["VECTOR_BACKEND"] = "qdrant"
os.environ["MLFLOW_TRACKING_URI"] = ""

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session", autouse=True)
def seeded():
    if not (ROOT / "data" / "delta" / "gold" / "gold_borrower_covenant_status").exists():
        from pipelines.seed import main
        main()
    yield
