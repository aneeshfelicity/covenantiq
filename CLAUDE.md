# CovenantIQ — notes for Claude
Interview portfolio prototype for SMBC Python AI Engineer role (synthetic data). Owner GitHub: aneeshfelicity.
- Spec/contract: docs/CONTRACTS.md. Python venv: `.venv` (3.11). Node (portable, not on PATH): C:\Users\anees\tools\node.
- Run all: `scripts/dev.ps1` (API :8000, MCP :8001, MLflow :5000, web :3000). Offline: `LLM_MODE=mock`.
- Checks: `.venv/Scripts/python -m pytest -q`, `python -m evals.runner --suite all`, `python -m evals.gate`, `ruff check .`.
- Re-run the eval gate after any change to backend/app/agents/nodes.py. Keys live in `.env` (gitignored) — never commit it.
- User prefers token-efficient work and parallel subagents for big tasks.

## Git rules (mandatory)
- Conventional Commits: `<type>(<scope>): <imperative summary ≤72 chars>`; types chore|feat|fix|refactor|test|docs|ci|perf|security; scopes repo|data|lakehouse|databricks|security|rag|agents|api|mcp|sdk|evals|frontend|ci.
- Small atomic commits, one per subsystem; no WIP/oops commits; no AI co-author trailers.
- One short-lived branch per change (`feat/...`, `fix/...`, `chore/...`), merged into an always-green `main` only after checks pass.
- Before EVERY commit: inspect `git status` (no blind `git add -A`); secret scan of `git diff --cached` (sk-, sk-ant-, AKIA, private keys, .env values); no .db/.parquet/_delta_log/qdrant/node_modules/.next staged; `ruff check .` + relevant pytest (frontend: `npx tsc --noEmit`).
- NEVER: push --force, reset --hard, checkout -- ., clean -fd, amend/rebase pushed commits, --no-verify. Never push until the user confirms.
- After each change: report branch, `git log --oneline -n 10`, files committed, and check results.
