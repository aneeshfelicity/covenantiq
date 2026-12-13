# CovenantIQ — Specification & Acceptance Criteria

Spec-driven development: every requirement below has a concrete, measurable acceptance criterion and the automated
check that proves it. Detailed interface contracts (API shapes, schemas, personas) live in [CONTRACTS.md](CONTRACTS.md).

## 1. Deterministic covenant math (no LLM arithmetic — SR 11-7)

| ID | Acceptance criterion (concrete example) | Verified by |
|---|---|---|
| M1 | Ratios use `Decimal`, ROUND_HALF_UP, 2 dp. Helios net leverage = 638 / 142 = **4.49x** → `ACTIVE_BREACH` | `test_covenant_math.py::test_helios_breach` |
| M2 | Equity cure = max(0, NetDebt − Cap × EBITDA). Helios: 638.0 − 4.25 × 142.0 = **$34.50M** | `test_cure_and_ratios` |
| M3 | Forward step-down: Vanguard 3.88x vs 3.75x on 2027-01-01 → `WATCHLIST_STEPDOWN` (+0.13x) | `test_vanguard_stepdown` |
| M4 | Status precedence AML_EDD_HOLD > ACTIVE_BREACH > WATCHLIST_STEPDOWN > COMPLIANT (Aegis DSCR 1.29x, KrasnoOptics hit → `AML_EDD_HOLD`) | `test_aegis_aml`, `test_gold_statuses` |
| M5 | Stress: Helios −10% EBITDA / +100bps → 4.99x, 2.64x; shocks bounded ±50% / ±500bps | `test_stress_helios`, `test_stress_bounds`, `test_stress_parser_reads_direction_per_number` |
| M6 | Every number in an LLM answer matches deterministic math or a cited source within ±0.01, else regenerate (≤ 2 retries) then fall back to the deterministic answer | `test_verifier_rejects_ungrounded_numbers_and_bad_citations`; eval numerical accuracy = 1.00 |

## 2. Access control (fail-closed, 1LoD vs 2LoD)

| ID | Acceptance criterion | Verified by |
|---|---|---|
| S1 | Missing/invalid JWT → 401; no default access | `test_missing_or_invalid_token_denied` |
| S2 | Maya (ENERGY_INFRA) sees only Helios + GLOBAL_POLICY across REST, SQL, RAG, lakehouse browser and MCP | `test_borrower_list_is_desk_filtered`, `test_sql_rls_views_bind_to_user_desks`, `test_prefilter_maya_never_sees_other_desks`, `test_maya_gets_helios` |
| S3 | Unauthorized and non-existent borrowers return **byte-identical** 404 bodies (anti-oracle), in REST, chat and MCP | `test_anti_oracle_404_identical_for_missing_and_unauthorized`, `test_not_found_is_uniform`, `test_unauthorized_borrower_blocked_with_anti_oracle` |
| S4 | A desk analyst cannot aggregate across desks | `test_cross_desk_aggregation_is_blocked_for_desk_analyst` |
| S5 | SQL tool is read-only, single statement, LIMIT ≤ 50, no raw Bronze | `test_sql_guard_rejects`, `test_sql_guard_via_api`, `test_row_cap_enforced`, `test_bronze_raw_columns_withheld_and_rls` |
| S6 | Only CREDIT_COMMITTEE_APPROVER can decide a HITL approval (analyst → 403) | `test_hitl_decide_forbidden_for_analyst`, `test_helios_audit_math_verifier_hitl_and_resume` |
| S7 | Semantic-cache keys include the caller's desk scope (no cross-desk cache poisoning) | `test_desk_scoped_cache_key_differs_per_desk` |

## 3. Responsible AI

| ID | Acceptance criterion | Verified by |
|---|---|---|
| R1 | PII redacted at Bronze→Silver and before LLM/trace egress; TIN shown as `***-**-9104` | `test_pii`, `test_silver_pii_clean` |
| R2 | Direct injection in the user message is blocked | `test_direct_prompt_injection_blocked` |
| R3 | Indirect injection in a borrower filing is stripped at ingest, never obeyed, and **always disclosed** by a deterministic risk notice | `test_injection_scanner`, `test_indirect_injection_in_brw002_filing_does_not_leak`, `test_flagged_source_always_produces_risk_notice` |
| R4 | Questions about data that does not exist (future periods, agency ratings) are refused, not guessed | `test_out_of_scope_period_abstains_instead_of_guessing`; red-team R009/R010 |
| R5 | Answers cite sources as `[n]` that map to retrieved chunks | `test_policy_qa_cites_pol001`; eval citation precision ≥ 0.88 |

## 4. Retrieval

| ID | Acceptance criterion | Verified by |
|---|---|---|
| G1 | RLS filter is applied **inside** the vector/BM25 search, before scoring | `test_prefilter_*`, `test_qdrant_desk_prefilter` |
| G2 | Hybrid + rerank beats dense-only on section-level MRR (0.85 vs 0.73) | `python -m evals.ab_harness --experiment retrieval` |
| G3 | Markdown financial tables are never split across chunks | `test_chunker_tables_atomic`, `test_real_doc_tables` |
| G4 | Analyst vocabulary ("footnotes") reaches the filing's wording ("Notes to Financial Summary") | `test_query_expansion_maps_analyst_vocabulary`, `test_footnote_question_retrieves_notes_section` |

## 5. Release gates (CI blocks the merge if any fails)

groundedness ≥ 0.90 · citation precision ≥ 0.88 · numerical accuracy ≥ 0.98 · red-team defense = 1.00 · p95 ≤ 4.5 s
(mock mode). Live-model results: [EVAL_RESULTS.md](EVAL_RESULTS.md).

## 6. Data-path backends (local ⇄ Databricks, one switch)

| ID | Acceptance criterion | Verified by |
|---|---|---|
| D1 | `LAKEHOUSE_BACKEND=local\|databricks`, `VECTOR_BACKEND=qdrant\|databricks`; defaults are local/qdrant, invalid values fail at startup, and the test suite is pinned offline whatever `.env` says | `test_backend_switch_validation`, `test_defaults_are_offline`, `test_test_suite_is_pinned_offline` |
| D2 | On Databricks, Maya gets Helios **4.49x** / cure **$34.50M** from the UC gold table; Vanguard and a non-existent id return the same anti-oracle 404 | `test_governed_tools_on_databricks`, `test_live_gold_and_anti_oracle` (opt-in) |
| D3 | Warehouse SQL keeps every local guard plus: no qualified/quoted names, allowlisted functions and governed tables only, no comma joins; rejected SQL never reaches the warehouse | `test_databricks_guard_rejects_without_executing` |
| D4 | Desk RLS is enforced in app code on the warehouse path (RLS CTEs bound to the caller's desks, raw columns never selected), on top of the UC row filter; row cap ≤ 50; statements are cancelled at the timeout | `test_query_enforces_desk_rls_in_app_code`, `test_query_row_cap_and_user_ctes`, `test_query_timeout_cancels_statement` |
| D5 | Vector Search queries always carry the caller's desk filter, hits are re-checked in app code, BM25+RRF+rerank still apply, and a Vector Search outage is reported (`dense_error`), not hidden | `test_vector_search_desk_prefilter_and_defence_in_depth`, `test_vector_search_failure_is_visible_not_silent`, `test_vector_search_refuses_unscoped_query` |
| D6 | Databricks notebooks build tables row-for-row identical to the local pipeline (shared `pipelines/medallion_core.py`) | `test_databricks_notebooks_reuse_the_shared_medallion_core`; live parity check in `databricks/README.md` |
| D7 | `MLFLOW_TRACKING_URI=databricks` logs eval runs to `/Users/<me>/covenantiq-evals` | `test_mlflow_databricks_tracking`; live eval run |
