import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session", autouse=True)
def seeded():
    if not (ROOT / "data" / "delta" / "gold" / "gold_borrower_covenant_status").exists():
        from pipelines.seed import main
        main()
    yield
