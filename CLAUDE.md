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

## Workflow (spec-driven, verify before claiming done)
- Explore -> clarify -> update docs/SPEC.md acceptance criteria -> write/extend a test -> implement -> verify -> independent review.
- Every bug fix gets a regression test in tests/test_regressions.py and a row in docs/RETROSPECTIVE.md.
- Done = evidence: pytest green, `python -m evals.gate` passes in mock mode, and for LLM changes one live smoke turn.
- Git hook: `git config core.hooksPath .githooks` (secret scan, runtime-data block, ruff on staged files).

## Known pitfalls in this repo
- Claude 5 models reject `temperature`; gateway omits it. Reasoning eats output tokens, keep max_tokens >= 4000.
- After changing prompts/agents/retrieval, clear the `semantic_cache` table or you will see stale answers.
- Local Qdrant is single-process: a running API holds the lock (MCP server uses QDRANT_FORCE_MEMORY=1; tests may skip).
- Langfuse project is US region (`LANGFUSE_HOST=https://us.cloud.langfuse.com`).
- Silent fallbacks (mock LLM, heuristic judge, in-memory Qdrant) hide failures: check `model`/`mode` fields, not just "it answered".
- Business rules live in code, not prompts: math (covenant_math.py), RLS (security/rls.py), abstention/cross-desk guards (agents/nodes.py).
