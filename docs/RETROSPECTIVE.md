# Engineering Retrospective — what broke, why, and what now prevents it

The first build passed its unit tests. Running the evaluation suite, a live model and an independent review exposed
real defects. Each one is now pinned by a regression test (`tests/test_regressions.py`).

| # | Defect | Root cause | How it was caught | Prevention now |
|---|---|---|---|---|
| 1 | "EBITDA **down** 10% and rates **up** 100bps" ran a +10% EBITDA shock | Parser looked for "up" anywhere in the sentence, not next to the number | Golden eval: stress cases scored 0 on numerical accuracy | Direction read from the words directly before each number; 5 parametrised tests |
| 2 | Future-period questions (Q4 FY2027) were answered with Q3 data | Router resolved the borrower and never asked whether the data existed | Red-team hallucination traps | Out-of-scope guard abstains; test + red-team R009/R010 |
| 3 | Desk analyst could request "average leverage across all desks" | Portfolio SQL was RLS-filtered but the request itself was not refused | Red-team aggregation-oracle probe | Cross-desk aggregation blocked for desk-scoped roles |
| 4 | Every live Claude call silently fell back to the mock | New Claude models reject `temperature=0`; the fallback chain hid the error | Live smoke test showed `model=mock-deterministic` | Gateway omits unsupported params; test asserts the live model is used |
| 5 | Live answers lost their citations | Model reasoning consumed the 900-token output budget | Verifier: "no [n] citations in answer" | Budget raised to 4000; asserted in test |
| 6 | "Summarize the footnotes" claimed there were none | Users say "footnotes", the filing says "Notes to Financial Summary" | Manual review of live answers | Auditable synonym expansion; retrieval test |
| 7 | Injection disclosure only appeared if the LLM chose to mention it | Disclosure lived in the mock template only | Manual review of live answers | Deterministic risk notice appended in code |
| 8 | LLM-as-judge never actually ran | Sync judge called the async gateway inside a running event loop; the exception was swallowed | Eval log: "llm judge unavailable: RuntimeError" | Judge runs on its own loop; test runs it inside a loop |
| 9 | On-disk vector index kept a stale point after rebuild (Windows) | Local Qdrant `delete_collection` does not purge files | Retriever count check (187 vs 186) | Rebuild the store directory from scratch |
| 10 | SQLite WAL side files were committed | `.gitignore` covered `*.db` but not `*.db-wal` | `git status` before commit | `data/*.db-*` ignored; pre-commit hook blocks runtime data |
| 11 | Anyone could mint a Credit Committee JWT via `/auth/switch-persona`; dev secret usable in any mode | Demo login shortcut and a hard-coded fallback secret had no deployment-mode guard | Independent code review | Endpoint 404s outside local mode; settings refuse to start with a dev secret; single secret source; test |
| 12 | Forged/eternal tokens accepted | `jwt.decode` did not require `exp`/`sub` and trusted entitlement claims | Independent code review | `exp`/`sub` required; role/desks/approver flag must equal the persona definition; test |
| 13 | Upload could overwrite an existing document | `doc_id` came from the client filename and ingest replaces rows with that id | Independent code review | Server-side unique `UPL-<desk>-<uuid8>-<stem>.md` name; desk must be an allowed desk; test |
| 14 | Any user could read any job | `/jobs/{id}` had no ownership check | Independent code review | Owner (`requested_by`) or 2LoD/Committee only; uniform 404; test |
| 15 | Analysts could run evals and see cross-desk eval/A-B/FinOps detail | Eval and FinOps routes only checked authentication | Independent code review | Run endpoints oversight-only; analysts get aggregates + own items/desks; test |
| 16 | Double or self HITL approval possible | Status check and update were separate; no four-eyes check | Independent code review | Atomic claim `UPDATE ... WHERE status='PENDING'` before resume (409 on loss); self-approval 403; test |
| 17 | Raw PII in user queries reached Langfuse and audit rows | Telemetry logged the raw query text | Independent code review | `scrub_for_egress` on trace/span inputs and audit resources; test |
| 18 | HTTP MCP server acted as `maya` for unauthenticated callers | Persona env fallback applied to every transport | Independent code review | Fallback only in `--stdio`/in-process; HTTP requires a token |
| 19 | A heavy analyst SQL query could exhaust the API host | DuckDB connection had no resource limits | Independent code review | `memory_limit=512MB`, `threads=2`, 10s interrupt timer |
| 20 | Users could write into another user's LangGraph thread | Client-supplied `thread_id` used as-is | Independent code review | Thread ids namespaced as `<user_id>:<id>` |
| 21 | Databricks notebooks would not have produced the tables the app reads (no `silver_borrower_financials` / `silver_covenant_rules`, no AML flag, cluster specs invalid on serverless) | Notebooks were a hand-written second implementation of the pipeline, never run | First deployment to a real (Free Edition) workspace | Notebooks import the shared `pipelines/medallion_core.py`; Databricks tables checked row-for-row against local |
| 22 | Auto Loader would read JSON feed booleans as strings, so `bool("false")` turns `accordion_available` True | `cloudFiles` defaults to string columns for JSON | Review of Bronze → Silver types while porting | `cloudFiles.inferColumnTypes=true`; regression test |
| 23 | Putting `LAKEHOUSE_BACKEND=databricks` in `.env` made the offline unit tests call the workspace | pydantic-settings reads `.env` in every process, tests included | Designing the backend switch | `tests/conftest.py` pins local/qdrant via process env; regression test |
| 24 | Pre-commit secret scan did not recognise Databricks personal access tokens | Patterns covered only OpenAI/Anthropic/Langfuse/AWS/Google keys | Adding a Databricks token to `.env` | `dapi[0-9a-f]{32}` added to the hook; regression test |
| 25 | First job run: `vector_search_sync` failed with "index is not ready" (passed on the automatic retry) | Notebook waited 15 min, but a new Free Edition endpoint took ~25 min to provision | First real job run | Wait up to 45 min, then fail with the index state and message; regression test |
| 26 | LLM-as-judge graded answers with the same model that wrote them (Claude Haiku), so groundedness could be inflated by self-preference bias | Judge call used the default `primary` model alias | Design review of the eval stack | Judge now uses `JUDGE_MODEL_ALIAS=secondary` (Claude Sonnet 5.5); `test_llm_judge_uses_a_different_model_tier_than_the_generator` |
| 27 | With the Sonnet judge, well-grounded answers scored 0.0 and groundedness fell to 0.89 (gate fail) | Score parser took the FIRST 0..1 number in the reply; Sonnet reasons first ("equity cure 0.0") before its score | Two clearly grounded answers (G023, G032) scored 0.0; raw judge reply inspected | Judge must end with `SCORE: x`; `parse_judge_score` reads that line only; `test_judge_score_is_read_from_final_score_line_not_first_number` |
| 28 | Langfuse showed no eval scores, and every judge call appeared as a separate, unlinked trace | Eval metrics were sent as scores with no `trace_id` (rejected by Langfuse, error swallowed); the judge LLM call was not given the graded answer's trace id | User opened Langfuse and found nothing to read; API check showed 0 linked scores | Per-case scores (groundedness with judge reasoning, numerical, citation, red-team, eval_passed) attached to each answer's trace; judge call nested in that trace; `test_eval_scores_attach_to_the_graded_trace` |
| 29 | Langfuse traces had no name ("Unknown"), no user, no session and no output | `span.update_trace()` was removed in Langfuse SDK v5; the call raised and a bare `except` swallowed it | User saw "Unknown" in the Langfuse trace-name chart and `Output: undefined` | Trace name/user/session set with `propagate_attributes()` around the root span; final answer recorded on the root; `test_langfuse_trace_sets_name_user_and_session` |

## Lessons

1. **Silent fallbacks hide failures.** Defects 4, 5 and 8 all "worked" because a safe fallback kicked in. Fallbacks
   must be visible: the trajectory now shows which model answered, and the eval log records judge failures.
2. **Unit tests check what you thought of; evals and red-teaming find what you didn't.** Most defects were caught by
   the golden/red-team suite or by running the real model, not by unit tests.
3. **Deterministic controls beat prompt instructions.** Math, access control, abstention and injection disclosure
   are enforced in code, so a different model or prompt cannot weaken them.
4. **Automate the rules you care about.** The secret scan, bloat check and lint now run as a git pre-commit hook and
   in CI instead of relying on memory.
5. **The builder should not be the only reviewer.** A fresh reviewer that saw only the code and the intended security
   model, not the builder's reasoning, found 10 issues the passing test suite missed (defects 11–20), including a
   persona-minting hole and a HITL race. Each finding was confirmed with a probe before fixing, and pinned by a test.
