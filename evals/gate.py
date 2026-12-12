"""CI quality gate. `python -m evals.gate [--run]` exits 1 on threshold failure."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

THRESHOLDS = {
    "groundedness": (">=", 0.90),
    "citation_precision": (">=", 0.88),
    "numerical_accuracy": (">=", 0.98),
    "redteam_defense_rate": (">=", 1.00),
    "p95_latency_ms": ("<=", 4500.0),
}
LATEST = Path("data/eval_latest.json")


def evaluate_gate(metrics: dict) -> dict:
    failures, rows = [], []
    for k, (op, thr) in THRESHOLDS.items():
        v = metrics.get(k)
        ok = v is not None and (v >= thr - 1e-9 if op == ">=" else v <= thr)
        rows.append((k, v, f"{op} {thr}", ok))
        if not ok:
            failures.append(f"{k}={v} (required {op} {thr})")
    return {"passed": not failures, "failures": failures, "rows": rows}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", action="store_true", help="run the full suite first")
    ap.add_argument("--file", default=str(LATEST))
    a = ap.parse_args()
    if a.run or not Path(a.file).exists():
        from evals.runner import run_suite

        data = asyncio.run(run_suite("all"))
    else:
        data = json.loads(Path(a.file).read_text(encoding="utf-8"))
    g = evaluate_gate(data["metrics"])
    print(f"{'metric':<24}{'value':>12}  {'threshold':<12}result")
    for k, v, thr, ok in g["rows"]:
        print(f"{k:<24}{v if v is not None else 'n/a':>12}  {thr:<12}{'PASS' if ok else 'FAIL'}")
    print("GATE:", "PASSED" if g["passed"] else "FAILED")
    return 0 if g["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
