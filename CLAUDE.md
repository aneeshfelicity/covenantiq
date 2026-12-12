# CovenantIQ — notes for Claude
Interview portfolio prototype for SMBC Python AI Engineer role (synthetic data). Owner GitHub: aneeshfelicity.
- Spec/contract: docs/CONTRACTS.md. Python venv: `.venv` (3.11). Node (portable, not on PATH): C:\Users\anees\tools\node.
- Run all: `scripts/dev.ps1` (API :8000, MCP :8001, MLflow :5000, web :3000). Offline: `LLM_MODE=mock`.
- Checks: `.venv/Scripts/python -m pytest -q`, `python -m evals.runner --suite all`, `python -m evals.gate`, `ruff check .`.
- Re-run the eval gate after any change to backend/app/agents/nodes.py. Keys live in `.env` (gitignored) — never commit it.
- User prefers token-efficient work and parallel subagents for big tasks.
