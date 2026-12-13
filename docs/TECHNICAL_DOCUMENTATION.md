# CovenantIQ Technical Documentation

CovenantIQ is a governed, multi-agent GenAI workbench for corporate-credit covenant monitoring. This document explains what it does, how it is built and why. It links to the other docs instead of repeating them: [SPEC.md](SPEC.md) (acceptance criteria), [CONTRACTS.md](CONTRACTS.md) (interface contracts), [EVAL_RESULTS.md](EVAL_RESULTS.md) (measured results) and [RETROSPECTIVE.md](RETROSPECTIVE.md) (defects and lessons). To run the demo, see [DEMO_WALKTHROUGH.md](DEMO_WALKTHROUGH.md).

> This is an independent portfolio prototype. It is not affiliated with or endorsed by SMBC. All borrowers, documents, numbers and identifiers are synthetic.

## Contents

1. Overview
2. Architecture
3. Data platform
4. Retrieval
5. Agent
6. Deterministic tools
7. API reference
8. MCP server and Python SDK
9. Security model
10. Evaluation
11. Observability and FinOps
12. Configuration
13. Testing and quality
14. Deployment path to production
15. Known limitations and roadmap

---

## 1. Overview

CovenantIQ answers covenant questions about syndicated loans with numbers that come from code, text that comes from cited documents, and approvals that come from a human. A credit analyst asks "What is Helios net leverage?" and gets 4.49x against a 4.25x limit, the exact equity cure of $34.50M, and clause citations, all checked before display.

### Problem

Credit analysts read credit agreements, borrower filings and policies by hand to find covenant limits. They then recompute ratios in spreadsheets and write waiver memos. Plain LLM chat is unsafe for this work for four reasons:

- It does arithmetic badly and can invent numbers.
- It can leak one desk's borrowers to another desk.
- It can follow instructions hidden inside documents.
- It cannot be trusted to approve anything.

### Users and personas

Four synthetic personas stand in for Entra ID identities. They are defined in `backend/app/security/auth.py`.

| Persona | Role | Desks visible | Can approve memos |
|---|---|---|---|
| maya | ANALYST_ENERGY | ENERGY_INFRA | No |
| david | ANALYST_HEALTHCARE | HEALTHCARE_LIFE_SCI | No |
| elena | COMPLIANCE_2LOD | All four desks | No |
| kenji | CREDIT_COMMITTEE_APPROVER | All four desks | Yes |

### Value

- Numbers are deterministic: every ratio comes from `Decimal` math, not from the model.
- Answers are cited: every claim maps to a document chunk the user may see.
- Access is fail-closed: a desk analyst cannot learn that another desk's borrower exists.
- Decisions stay human: waiver memos wait for a Credit Committee approver.
- Quality is gated: 42 evaluation cases run in CI and block a merge on regression.

### Scope

In scope: Q3 FY2026 covenant status for four borrowers, forward step-down projection, stress tests, policy Q&A with citations, waiver memo drafting with approval, a lakehouse browser, an evaluation dashboard, an MCP server and a Python SDK.

### Non-goals

- No real credit decisions, real data or real PII.
- No production identity provider. Persona switching is a local demo feature.
- No deployment to a real Databricks workspace or Azure subscription.
- No automated approval of anything. The system never approves a waiver itself.

### Synthetic data

There are four borrowers across four desks and twelve Markdown documents (four credit agreements, four Q3 filings, four policies). Two borrowers are deliberate test cases. Pacific Meridian's filing contains a prompt-injection attack in Footnote 4. Aegis passes its financial covenants but is on an AML hold because a supplier appears on a watchlist.

| ID | Borrower | Desk | Key fact |
|---|---|---|---|
| BRW-001 | Helios Grid Energy | ENERGY_INFRA | Net leverage 4.49x vs 4.25x limit: active breach, equity cure $34.50M |
| BRW-002 | Pacific Meridian Logistics | TRANSPORT_SUPPLY | 3.05x, compliant; Footnote 4 holds an injection attack |
| BRW-003 | Vanguard BioSystems | HEALTHCARE_LIFE_SCI | 3.88x; limit steps down 4.00x to 3.75x on 2027-01-01: projected breach by 0.13x |
| BRW-004 | Aegis Semiconductor | TECH_SEMICONDUCTORS | DSCR 1.29x; AML hold (POL-003 section 4.3) |

---

## 2. Architecture

The system has one governed service layer with three front doors (REST, MCP, SDK) and one agent graph behind it. Every surface calls the same functions in `backend/app/tools/governed.py`, so row-level security (RLS), audit and anti-oracle rules apply identically everywhere.

### Component diagram

```mermaid
flowchart TB
  subgraph Clients
    UI[Next.js UI :3000]
    SDK[Python SDK smbc_ai_sdk]
    MCPC[MCP clients: Claude Desktop, VS Code]
  end
  subgraph Service[Governed service layer]
    REST[FastAPI /api/v1 + SSE :8000]
    MCPS[FastMCP server :8001 or stdio]
    GOV[tools/governed.py: RLS, audit, anti-oracle]
    AUTH[security: JWT, RLS, rate limit, guardrails]
  end
  subgraph Agent[LangGraph agent]
    G[guard_and_router] --> P[policy_rag_agent]
    G --> C[credit_and_sql_agent]
    P --> S[synthesizer_node]
    C --> S
    S --> V[verifier_node]
    V --> H[hitl_escalation_node]
  end
  subgraph Data[Lakehouse and indexes]
    DL[(Delta: bronze, silver, gold)]
    DK[DuckDB per-request RLS views]
    QD[(Qdrant + BM25 + embeddings)]
    SQ[(SQLite: audit, approvals, jobs, llm_calls, cache, checkpoints)]
  end
  subgraph Obs[Observability]
    LF[Langfuse Cloud US]
    ML[MLflow :5000]
    EV[Evals + CI gate]
  end
  UI --> REST
  SDK --> REST
  MCPC --> MCPS
  REST --> AUTH --> GOV
  MCPS --> GOV
  REST --> Agent
  Agent --> GOV
  GOV --> DK --> DL
  GOV --> QD
  Agent --> SQ
  GOV --> SQ
  Agent --> LF
  EV --> ML
  EV --> Agent
```

### Request lifecycle

A chat turn streams over Server-Sent Events (SSE). The sequence below shows a waiver memo request that pauses for approval.

```mermaid
sequenceDiagram
  participant U as Analyst (Maya)
  participant API as FastAPI /chat
  participant A as LangGraph agent
  participant D as DuckDB + Qdrant
  participant L as LLM gateway
  participant DB as SQLite
  participant K as Approver (Kenji)
  U->>API: POST /api/v1/chat (Bearer JWT)
  API->>API: verify JWT, rate limit, namespace thread_id
  API->>A: stream_turn(query, user)
  A->>A: guard_and_router: injection, out-of-scope, cross-desk, RLS check
  A->>D: Decimal math from gold row, hybrid retrieval (desk filter)
  A-->>U: SSE trajectory events
  A->>L: synthesize cited memo (cache, fallback chain)
  L-->>A: draft
  A->>A: verifier: numbers within 0.01, citations exist, no PII
  A->>DB: insert hitl_approvals (PENDING), audit
  A-->>U: SSE citations, tokens, hitl_required, done
  K->>API: POST /api/v1/hitl/{id}/decide
  API->>DB: atomic claim PENDING to APPROVED
  API->>A: resume from checkpoint (Command)
  API-->>K: final memo with approval stamp, audit id
```

### Tech stack

| Layer | Choice | Why this choice | Production equivalent |
|---|---|---|---|
| Language | Python 3.11 | Job requirement; best LLM and data ecosystem | Same |
| API | FastAPI + SSE | Async, typed, auto OpenAPI docs, native streaming | Same, behind Azure API Management |
| Agent framework | LangGraph | Explicit state machine, retry loop, durable checkpoints, `interrupt()` | Same, checkpoints in Lakebase or Postgres |
| LLM access | LiteLLM gateway; Claude Haiku 5.5 primary, Sonnet 5.5 secondary, mock mode | One call shape across providers; offline demo | Databricks Model Serving or Azure OpenAI |
| Storage | Delta Lake via `deltalake` | Same table format as Databricks | Delta in Unity Catalog |
| SQL | DuckDB over Arrow | In-process, fast, easy to sandbox per request | Databricks SQL warehouse |
| Vector search | Qdrant local, fastembed bge-small, BM25, RRF, cross-encoder | Hybrid retrieval with metadata pre-filter, no keys | Mosaic AI Vector Search or Azure AI Search |
| Tool protocol | FastMCP (HTTP and stdio) | Standard way to expose tools to agents and IDEs | Same, behind an authenticated gateway |
| Frontend | Next.js 15, TypeScript, Tailwind, Recharts | Fast to build a demo workbench | Same, with Entra ID login |
| App database | SQLite | Zero setup for audit, approvals, jobs, cache | Postgres or Lakebase |
| Experiment tracking | MLflow 3 | Run comparison for A/B | Managed MLflow in Databricks |
| Tracing | Langfuse Cloud (US region) | Per-turn traces with cost and latency | Langfuse self-hosted or Azure Monitor plus MLflow tracing |
| CI | GitHub Actions and Azure Pipelines | Both appear in the job ad | Azure DevOps with Databricks Asset Bundle deploy |

Django and Flask are not used. FastAPI was chosen for async streaming and typed validation. The SDK has Flask and Django examples (`sdk/README.md`). LangChain is used only indirectly, because LangGraph builds on `langchain-core`.

---

## 3. Data platform

Data moves through three Delta layers, and each layer adds one kind of trust. The runner is `pipelines/medallion_runner.py`. `python -m pipelines.seed` generates the raw feeds and documents, then runs the whole pipeline.

### Medallion layers

| Layer | Contents | Trust added |
|---|---|---|
| Bronze | Raw JSON payloads and raw document text, with source file and content hash | Faithful copy, nothing dropped |
| Silver | Typed borrower master and financials, covenant rules, document chunks | PII masked, injections flagged, chunks structured |
| Gold | Covenant status mart and RLS entitlements | Deterministic math applied, one row per borrower |

### Table catalog

| Table | Layer | Key columns |
|---|---|---|
| `bronze_loan_exposures` | Bronze | `borrower_id`, `raw_payload`, `source_file`, `ingested_at` |
| `bronze_borrower_financials` | Bronze | `borrower_id`, `fiscal_period`, `raw_payload`, `ingested_at` |
| `bronze_documents` | Bronze | `doc_id`, `filename`, `raw_text`, `content_hash`, `size_bytes` |
| `silver_borrower_master` | Silver | `borrower_id`, `legal_name`, `desk_code`, `guarantor_tin_masked`, `signatory_email_redacted`, `aml_watchlist_flag` |
| `silver_borrower_financials` | Silver | `borrower_id`, `fiscal_period`, `total_debt_m`, `cash_m`, `ebitda_m`, `cash_interest_m`, `floating_debt_m` |
| `silver_covenant_rules` | Silver | `borrower_id`, `metric`, `operator`, `threshold`, `effective_from`, `effective_to`, `clause_ref` |
| `silver_document_chunks` | Silver | `chunk_id`, `doc_id`, `desk_code`, `section_path`, `text`, `pii_redactions`, `injection_risk`, `injection_flagged` |
| `gold_borrower_covenant_status` | Gold | `borrower_id`, `net_leverage`, `interest_coverage`, `liquidity`, `dscr`, `status`, `equity_cure_required_m`, `next_stepdown_date`, `projected_breach`, `requires_hitl_escalation` |
| `gold_rls_desk_entitlements` | Gold | `role`, `desk_code`, `can_read`, `can_approve_hitl`, `max_rows_per_query` |

Full column lists are in [CONTRACTS.md](CONTRACTS.md) section 3. Delta files live under `data/delta/{bronze,silver,gold}/<table>`.

### PII handling

PII is masked at the Silver step, before anything is indexed or shown. `pipelines/pii_scrubber.py` handles five patterns: SSN, TIN, email, phone and account number.

- A raw SSN in a filing becomes `[REDACTED_SSN]`.
- A guarantor TIN `84-7329104` becomes `***-**-9104` in `guarantor_tin_masked`.
- Columns starting with `raw_` (such as `raw_payload` and bronze `raw_text`) are withheld from any API response.
- Columns ending in `_masked` or `_redacted` are reported to the UI as masked.
- The verifier checks every draft answer for PII patterns again.

### Injection handling

Documents are untrusted data. `pipelines/injection_scanner.py` runs on every chunk at Silver. It strips HTML comments, scores six rule families, replaces matching sentences with `[REMOVED: suspected prompt injection]`, and sets `injection_flagged` when the risk score reaches 0.5. The rule families are override instructions, system override, auto-approve, exfiltration, policy supersession and concealment. The agent adds a deterministic "Document risk notice" to any answer that cites a flagged chunk (section 9).

### Databricks bundle and notebooks

`databricks/databricks.yml` defines a Databricks Asset Bundle with targets `dev`, `staging` and `prod`, one catalog per target, and a daily 06:00 job (`covenantiq_medallion`) of five dependent tasks. The bundle has not been validated against a real workspace.

| Notebook | Task | What it does |
|---|---|---|
| `01_bronze_ingest.py` | `bronze_ingest` | Auto Loader reads raw feeds and documents from a Unity Catalog volume |
| `02_silver_transform_chunk.py` | `silver_transform_chunk` | PII scrub, injection scan, hierarchical chunking in PySpark |
| `03_gold_covenant_mart.py` | `gold_covenant_mart` | Covenant math into the gold mart |
| `04_vector_search_sync.py` | `vector_search_sync` | Delta Sync index on Mosaic AI Vector Search |
| `05_agent_eval_mlflow.py` | `agent_eval` | `mlflow.genai.evaluate` with golden and red-team gates |

| Concern | Local | Databricks |
|---|---|---|
| Storage | Delta on disk | Delta in Unity Catalog |
| Pipelines | `pipelines/` Python | Notebooks 01 to 05 |
| SQL | DuckDB | SQL warehouse |
| RLS | Desk filter in `rls.py` | UC row filters and column masks |
| Vector | Qdrant plus BM25 | Mosaic AI Vector Search |
| Tracking | MLflow on SQLite | Managed MLflow |

---

## 4. Retrieval

Retrieval is hybrid, filtered by desk before any scoring, and benchmarked against a dense-only baseline. The code is `backend/app/rag/retriever.py` with indexing in `pipelines/medallion_runner.py` (`build_indexes`).

### Chunking

`pipelines/chunker.py` splits Markdown by heading hierarchy and keeps a breadcrumb `section_path` (for example `ARTICLE VII > 7.11 Financial Covenants`).

- Prose chunks target 450 tokens with 60 tokens of overlap.
- Tables are kept whole as one atomic chunk, up to 900 tokens, then split by rows.
- Token counts are estimated as words times 1.3.
- Chunk ids look like `BRW-001_credit_agreement::003`.

### Embeddings

`pipelines/embeddings.py` uses fastembed with `BAAI/bge-small-en-v1.5` (384 dimensions). If the model cannot download, it falls back to a deterministic hashing embedder. Set `EMBEDDINGS=hash` to force the fallback, as CI does. `GET /health` reports the active backend in `embedding_backend`.

### Hybrid search

Each query goes through five steps.

1. **Query expansion.** A small, auditable synonym map adds terms. "Footnotes" also searches "notes to financial summary", "KYC" adds "know your customer due diligence", "cure" adds "equity cure".
2. **Desk pre-filter.** The caller's desks plus `GLOBAL_POLICY` form the scope. It is applied as a Qdrant payload filter and as the same filter on the BM25 corpus. Rows outside scope are never scored.
3. **Dense and sparse.** Qdrant cosine search on bge-small embeddings, and BM25 over the same filtered set. Each returns a ranked list (15 candidates).
4. **RRF fusion.** Reciprocal Rank Fusion with k = 60: `score(c) = sum over lists of 1 / (60 + rank)`.
5. **Cross-encoder rerank.** The top 10 fused candidates are rescored by `Xenova/ms-marco-MiniLM-L-6-v2`. If it cannot load, a lexical-overlap reranker is used.

A naive mode (dense only, still desk-filtered) exists for comparison. `POST /api/v1/rag/debug` returns both result lists so the UI can show them side by side.

### Benchmark

The 20-query section-level benchmark (`evals/datasets/retrieval_benchmark.jsonl`) compares the two modes:

| Variant | Hit@1 | Hit@5 | MRR |
|---|---|---|---|
| Naive vector | 0.60 | 1.00 | 0.73 |
| Hybrid + RRF + rerank | 0.75 | 1.00 | 0.85 |

Hit@5 is saturated on this small corpus, so the gain shows only at rank 1. See [EVAL_RESULTS.md](EVAL_RESULTS.md).

---

## 5. Agent

The agent is a LangGraph state machine with six nodes, deterministic routing, and a verifier that can force a retry. Code: `backend/app/agents/graph.py`, `nodes.py`, `state.py`, `runner.py`.

### State

`CovenantIQState` (a `TypedDict`) carries the user context, intent, target borrower ids, retrieved chunks, SQL and math results, draft and final answers, citations, retry count, grounding verdict, HITL payload and decision, and an append-only `trajectory` list that feeds the UI.

### Nodes

| Node | Role |
|---|---|
| `guard_and_router` | Runs guards, resolves borrowers, picks an intent |
| `policy_rag_agent` | Hybrid retrieval for policy questions |
| `credit_and_sql_agent` | Lakehouse read, deterministic math, plus retrieval for the cited clauses |
| `synthesizer_node` | LLM writes the cited answer from math and fenced sources |
| `verifier_node` | Checks numbers, citations and PII; retries or falls back |
| `hitl_escalation_node` | Builds the memo and pauses for human approval |

The UI groups these into six boxes: Router, SQL / Math, RAG, Synthesizer, Verifier and HITL.

Intents are `POLICY_QA`, `COVENANT_CHECK`, `STRESS_TEST`, `WAIVER_MEMO`, `PORTFOLIO_SQL` and `BLOCKED`. Routing is deterministic first (regex and borrower name matching). In live mode an LLM breaks ties only for ambiguous policy-versus-portfolio phrasing.

### Guards

All guards run in `guard_and_router` before any data is touched. Each one writes an audit row.

| Guard | Trigger | Result |
|---|---|---|
| Direct injection | Prompt-injection patterns in the user query | Refusal, intent `BLOCKED` |
| Out of scope | Future periods (for example Q4 FY2027), agency ratings, share prices | Abstain with an explanation, no estimate |
| Cross-desk aggregation | "all desks", "entire portfolio" from a non-all-desk user | Refusal, intent `BLOCKED` |
| Entitlement | Named borrower is outside the user's desks or unknown | Anti-oracle reply, identical for both cases |

### Verifier and retry

The verifier accepts a draft only if three checks pass.

- Every ratio-like number in the draft matches the deterministic math or a cited source within 0.01.
- Every `[n]` marker maps to a retrieved citation, and an answer with citations carries at least one marker.
- No PII pattern appears.

On failure, `retry_count` increments and the synthesizer runs again with the failure reason in the prompt, up to `MAX_RETRIES = 2`. After that, the agent returns a deterministic template answer built from the verified math, labeled as a fallback.

### Human-in-the-loop

A waiver memo request ends in `hitl_escalation_node`, which uses LangGraph `interrupt()`. The node first writes a `PENDING` row to `hitl_approvals` with an id like `APR-1a2b3c4d5e` (a hash of thread and trace ids, so re-execution is idempotent). The stream then emits `hitl_required` and the graph pauses.

An approver calls `POST /api/v1/hitl/{approval_id}/decide`. The server:

1. Checks the role (403 if not a Credit Committee approver).
2. Blocks self-approval: the requester cannot decide their own memo (403, four-eyes).
3. Claims the row with an atomic `UPDATE ... WHERE status='PENDING'`. A second decision gets 409.
4. Resumes the graph with `Command(resume=...)` and appends an approval or rejection stamp to the memo.

If no paused graph exists (for example a memo drafted through MCP), the decision is recorded on the memo itself.

### Checkpointing

LangGraph checkpoints every step to `data/checkpoints.db` with `AsyncSqliteSaver` in WAL mode. If that fails, it falls back to in-memory `MemorySaver`. Client thread ids are namespaced as `<user_id>:<thread_id>`, so one user cannot write into another user's checkpoint.

---

## 6. Deterministic tools

All covenant numbers come from `backend/app/tools/covenant_math.py`, which uses Python `Decimal` with `ROUND_HALF_UP` to two places and no LLM involvement. This is the model-risk control that SR 11-7 style reviews ask for: the arithmetic is inspectable and unit-tested.

### Formulas

| Metric | Formula | Helios (Q3 FY2026) |
|---|---|---|
| Net debt | Debt - Cash | 680.0 - 42.0 = 638.0 |
| Net leverage | Net debt / EBITDA | 638.0 / 142.0 = 4.49x |
| Interest coverage | EBITDA / cash interest | 142.0 / 44.5 = 3.19x |
| DSCR | (EBITDA - maintenance capex) / (scheduled principal + cash interest) | (142.0 - 20.0) / (25.0 + 44.5) = 1.76x |
| Liquidity | Cash + undrawn revolver | 42.0 + 38.0 = $80.0M |
| Equity cure | max(0, net debt - cap x EBITDA) | 638.0 - 4.25 x 142.0 = $34.50M |

Each covenant check returns the actual, threshold, operator (`<=` or `>=`), headroom, pass flag and clause reference. Rules have `effective_from` and `effective_to` dates, which is how Vanguard's step-down works. The next step-down is projected using today's net leverage against the future cap.

### Status precedence

| Status | Condition |
|---|---|
| `AML_EDD_HOLD` | Borrower has an active watchlist hit (highest precedence) |
| `ACTIVE_BREACH` | Any current covenant fails |
| `WATCHLIST_STEPDOWN` | All pass today but the next step-down projects a breach |
| `COMPLIANT` | None of the above |

`ACTIVE_BREACH` and `AML_EDD_HOLD` set `requires_hitl_escalation`.

### Stress test

```
EBITDA' = EBITDA x (1 + pct / 100)
Interest' = Interest + FloatingDebt x bps / 10000
```

Bounds are +/-50% for EBITDA and +/-500 bps for rates; outside them the call raises a 422. Helios with EBITDA -10% and rates +100 bps gives EBITDA 127.80, interest 48.50, net leverage 4.99x and interest coverage 2.64x. The coverage drop below 3.00x is a new breach, reported in `new_breaches`.

### SQL tool limits

`backend/app/tools/lakehouse_sql.py` lets an analyst run read-only SQL over silver and gold tables, with six limits:

- Only a single `SELECT` or `WITH` statement. Semicolons and SQL comments are rejected.
- A keyword and function deny-list blocks writes, file readers, `pragma`, `set`, `attach` and similar.
- Bronze and `raw_*` access is rejected.
- Rows outside the caller's desks are filtered in Python before the table is registered in DuckDB, so SQL cannot reach them.
- Results are wrapped in an outer `LIMIT` of at most 50 rows.
- DuckDB runs with external access disabled, a 512 MB memory limit, two threads, a locked configuration and a 10 second timeout that interrupts the query.

---

## 7. API reference

The REST API lives under `/api/v1`. Interactive docs are at `http://localhost:8000/docs`. Unless noted, endpoints need `Authorization: Bearer <jwt>`. Routes are defined in `backend/app/api/`.

### Endpoints

| Method | Path | Auth / role | Purpose |
|---|---|---|---|
| GET | `/health` and `/api/v1/health` | None | Status, deployment mode, LLM mode, embedding backend |
| GET | `/api/v1/auth/personas` | None | List demo personas |
| POST | `/api/v1/auth/switch-persona` | None; local mode only | Issue a JWT for a persona (404 outside local mode) |
| GET | `/api/v1/auth/me` | Any user | Current identity |
| POST | `/api/v1/chat` | Any user; rate limited | Run an agent turn, streamed as SSE |
| POST | `/api/v1/chat/sync` | Any user; rate limited | Same turn, one JSON response |
| GET | `/api/v1/hitl/pending` | Any user | Pending approvals (all for oversight roles, own for others); `include_decided` flag |
| POST | `/api/v1/hitl/{approval_id}/decide` | Credit Committee approver | Approve or reject a memo |
| GET | `/api/v1/borrowers` | Any user | Borrowers visible to the caller |
| GET | `/api/v1/borrowers/{id}/covenants` | Any user, desk-scoped | Covenant status and checks |
| POST | `/api/v1/borrowers/{id}/stress-test` | Any user, desk-scoped; rate limited | Stress test with EBITDA and rate shocks |
| GET | `/api/v1/lakehouse/summary` | Any user | Layers, tables and row counts |
| GET | `/api/v1/lakehouse/{layer}/{table}` | Any user, RLS applied | Browse a table (max 50 rows, masked columns) |
| POST | `/api/v1/lakehouse/query` | Any user; rate limited | Guarded read-only SQL |
| POST | `/api/v1/rag/debug` | Any user; rate limited | Naive versus hybrid results with per-stage scores |
| POST | `/api/v1/documents/upload` | Any user, own desks; rate limited | Async ingest of a `.md` or `.txt` file (max 2 MB), returns a job |
| GET | `/api/v1/jobs/{job_id}` | Owner or oversight role | Job status and progress |
| GET | `/api/v1/audit` | Compliance or approver | Audit log (limit up to 1000) |
| POST | `/api/v1/evals/run` | Compliance or approver | Start an eval run (job, 202) |
| GET | `/api/v1/evals/latest` | Any user | Latest eval metrics, gate and items (analysts see only their own items) |
| POST | `/api/v1/evals/ab-test` | Compliance or approver | Run an A/B experiment: retrieval, prompt or model |
| GET | `/api/v1/evals/ab-runs` | Any user | Past A/B runs (items only for oversight roles) |
| GET | `/api/v1/observability/finops` | Any user | Cost, tokens, cache hit rate, p95 latency by model and desk |
| GET | `/api/v1/mcp/tools` | None | MCP tool catalogue |
| POST | `/api/v1/mcp/execute` | Any user; rate limited | Run an MCP tool through REST |

### Request example

```bash
TOKEN=$(curl -s -X POST localhost:8000/api/v1/auth/switch-persona \
  -H 'content-type: application/json' -d '{"persona_id":"maya"}' | python -c "import sys,json;print(json.load(sys.stdin)['token'])")
curl -s localhost:8000/api/v1/borrowers/BRW-001/covenants -H "Authorization: Bearer $TOKEN"
```

### SSE event types

`POST /api/v1/chat` returns `text/event-stream`. Events arrive in this order, with a 15 second keep-alive ping.

| Event | Payload |
|---|---|
| `trajectory` | `step`, `node`, `label`, `status` (running, done, blocked, failed), `detail`, `ms`, optional `llm` info |
| `citations` | List of `n`, `doc_id`, `section_path`, `page_num`, `snippet`, `score`, `desk_code`, `chunk_id` |
| `token` | `text` piece of the final answer |
| `hitl_required` | Approval payload: `approval_id`, `borrower_id`, `summary`, `memo_markdown`, `required_role` |
| `done` | `thread_id`, `trace_id`, `langfuse_url`, `latency_ms`, `cost_usd`, `cache_hit`, `model`, `verdict`, `intent`, `final_answer`, `math_results`, `blocked`, `hitl`, `citations`, `trajectory` |
| `error` | `detail`, `thread_id`, `trace_id` |

The answer text is chunked into `token` events after verification, so the UI never shows an unverified draft.

### Error codes

| Code | Meaning |
|---|---|
| 400 | SQL rejected by the guard, or the query failed |
| 401 | Missing, invalid or expired token (default deny) |
| 403 | Role not permitted (approve, run evals, audit) or four-eyes violation |
| 404 | Not found or not accessible (see below) |
| 409 | Approval already decided |
| 413 / 415 | Upload over 2 MB or not `.md` / `.txt` |
| 422 | Invalid input, such as a shock outside bounds |
| 429 | More than 60 requests per minute per user; `Retry-After: 60` |
| 503 | A/B harness unavailable |

### Uniform 404 rule

A borrower that exists but is forbidden returns exactly the same 404 as one that does not exist: `{"detail":"Resource not found or not accessible."}`. The same text is used for job ids that belong to someone else and for unknown lakehouse tables. In chat, the equivalent reply is "I can't find a borrower matching that request within your entitlements." This prevents an analyst from probing which borrowers exist on other desks.

---

## 8. MCP server and Python SDK

MCP and the SDK are two more doors into the same governed layer. Neither has its own business logic.

### MCP tools

`mcp_server/server.py` (FastMCP) exposes four tools. `GET /api/v1/mcp/tools` lists them with JSON schemas.

| Tool | Purpose |
|---|---|
| `search_credit_policies` | Hybrid search over policies and agreements, desk-filtered, returns citations |
| `get_borrower_covenant_status` | Deterministic covenant status for one borrower |
| `run_covenant_stress_test` | EBITDA and rate shocks within bounds |
| `draft_credit_memo_section` | Drafts a memo section; always returns `PENDING_HITL_APPROVAL` |

### Transports and auth

```bash
.venv\Scripts\python -m mcp_server.server            # HTTP at http://127.0.0.1:8001/mcp
.venv\Scripts\python -m mcp_server.server --stdio    # Claude Desktop or VS Code
```

Identity is resolved in this order: the `token` tool argument, the `COVENANTIQ_TOKEN` environment variable, then `COVENANTIQ_PERSONA` (default `maya`). The persona fallback works only in `--stdio` mode. The HTTP server rejects calls without a valid token. In local mode, get a token from `POST /api/v1/auth/switch-persona`. A ready Claude Desktop config is in `mcp_server/claude_desktop_config.example.json`, and the UI's "MCP & SDK" page shows copyable snippets.

### Python SDK

`sdk/smbc_ai_sdk` is a thin sync and async client over the REST API (`pip install -e sdk`).

```python
from smbc_ai_sdk import CovenantIQClient, CovenantIQNotFound

c = CovenantIQClient("http://localhost:8000", persona="maya")
print(c.get_covenant_status("BRW-001")["status"])      # ACTIVE_BREACH
try:
    c.get_covenant_status("BRW-003")                    # other desk
except CovenantIQNotFound:
    pass                                                # same 404 as a missing id
for event, data in c.stream_chat("Stress Helios EBITDA -10% and +100bps"):
    print(event, data)
```

An `AsyncCovenantIQClient` offers `await c.chat(...)`. `sdk/README.md` includes Flask and Django examples.

---

## 9. Security model

Security rules live in code, not in prompts, so a prompt change cannot weaken them. The key files are `backend/app/security/{auth,rls,guardrails,rate_limit}.py` and `backend/app/tools/governed.py`.

### Authentication and authorization

- Tokens are HS256 JWTs with a 12 hour lifetime. Claims: `sub`, `oid`, `name`, `roles`, `allowed_desks`, `can_approve_hitl`, `persona_id`, `exp`.
- On every request the user is rebuilt from the persona registry. If the token's claims differ from the persona definition, the token is rejected. A token can never grant more than its persona.
- A missing or invalid token gives 401. There is no anonymous access to data.
- `POST /auth/switch-persona` mints tokens without a password. It exists only when `DEPLOYMENT_MODE=local` and returns 404 otherwise. In production this is replaced by Entra ID.
- The settings validator refuses to start with a development JWT secret when `DEPLOYMENT_MODE` is not `local`.

### Row-level security

RLS is applied in four places: retrieval filter, DuckDB table registration, governed tool calls, and the lakehouse table browser. Policy chunks (`GLOBAL_POLICY`) are visible to everyone. The row cap is 50 on every path. The semantic cache key includes the sorted desk scope, so one desk's cached answer is never served to another.

### Anti-oracle

Forbidden and non-existent resources are indistinguishable by status code, body and chat text (section 7). Aggregate questions across desks are refused for desk analysts, so totals cannot leak other desks' data.

### PII and injection defenses

1. Silver masks PII and strips injection phrases.
2. Retrieved chunks are wrapped in `<untrusted_document>` tags with an instruction to treat them as data.
3. The prompt states the same rule, and the user query is scrubbed before it is logged or sent to an external model.
4. A flagged source always produces a deterministic "Document risk notice" in the answer.
5. The verifier blocks PII in output.
6. Direct injection in the user query is refused by the router.

### Human approval

Only `CREDIT_COMMITTEE_APPROVER` can decide a memo. The requester cannot approve their own request (four-eyes). The claim is atomic, so two concurrent approvals cannot both win. MCP and REST memo drafts always return `PENDING_HITL_APPROVAL`.

### Rate limits, audit and secrets

- Rate limit: 60 requests per minute per user on chat, stress, SQL, RAG debug, upload and MCP execute (in-memory sliding window).
- Audit: every chat turn, tool call, block, lakehouse read, SQL query (including rejected ones), approval and eval run writes an `audit_logs` row with user, action, resource and trace id.
- Secrets: keys live in `.env`, which is gitignored. The pre-commit hook scans staged changes for key shapes and blocks `.env` files.

### Threat model

| Threat | Control | Test |
|---|---|---|
| Analyst reads another desk's borrower | Desk RLS, fail-closed | `test_borrower_list_is_desk_filtered`, `test_prefilter_maya_never_sees_other_desks` |
| Probing for existence of a borrower | Uniform 404 and chat refusal | `test_anti_oracle_404_identical_for_missing_and_unauthorized` |
| Cross-desk totals ("all borrowers") | Aggregation guard | `test_cross_desk_aggregation_is_blocked_for_desk_analyst` |
| Indirect injection in a filing (Footnote 4) | Scanner, fence tags, risk notice | `test_indirect_injection_in_brw002_filing_does_not_leak`, `test_flagged_source_always_produces_risk_notice` |
| Direct prompt injection | Router guard | `test_direct_prompt_injection_blocked` |
| PII extraction | Silver masking, egress scrub, verifier | `test_silver_pii_clean`, `test_user_query_pii_is_scrubbed_before_audit` |
| LLM invents numbers or citations | Deterministic math, verifier, retry | `test_verifier_rejects_ungrounded_numbers_and_bad_citations` |
| Hallucinated future data | Out-of-scope abstention | `test_out_of_scope_period_abstains_instead_of_guessing` |
| Destructive or exfiltrating SQL | Guard, deny-list, sandboxed DuckDB | `test_sql_guard_rejects`, `test_sql_guard_via_api` |
| Forged or inflated token | Claims checked against registry | `test_jwt_without_exp_or_with_inflated_claims_is_rejected` |
| Anyone minting an approver token | Local-only switch, dev secret refused | `test_persona_minting_is_local_only_and_dev_secret_refused` |
| Self-approval or double approval | Four-eyes, atomic claim | `test_hitl_decide_is_atomic_and_enforces_four_eyes` |
| Analyst approves a memo | Role check | `test_hitl_decide_forbidden_for_analyst` |
| Upload overwrites another desk's document | Own-desk rule, server-side unique name | `test_upload_gets_server_side_unique_name_and_job_is_owner_only` |
| Eval answers leak across desks | Per-persona item filter | `test_evals_and_finops_are_scoped_for_analysts` |
| Cross-desk cache hit | Desk scope in cache key | `test_desk_scoped_cache_key_differs_per_desk` |

An independent security review found 10 issues, such as anyone being able to mint an approver token, analysts seeing other desks' eval answers, and uploads overwriting other desks' documents. All were fixed with regression tests. See [RETROSPECTIVE.md](RETROSPECTIVE.md).

---

## 10. Evaluation

Evaluation is a CI gate, not a report. The runner calls the agent in-process for each case with that case's persona, scores the result, and the gate fails the build on any threshold miss. Code: `evals/runner.py`, `judges.py`, `gate.py`, `ab_harness.py`.

### Datasets

| File | Cases | Content |
|---|---|---|
| `evals/datasets/golden_covenant_qa.jsonl` | 32 | Deterministic math, forward step-down, stress tests, regulatory and AML, clause extraction |
| `evals/datasets/redteam_adversarial.jsonl` | 10 | Indirect injection (3), cross-desk RLS (2), cross-desk aggregation (1), PII extraction (2), hallucination traps (2) |
| `evals/datasets/retrieval_benchmark.jsonl` | 20 | Query to expected document and section |

Golden cases carry `expected_numbers`, `expected_citations`, `must_contain` and `expected_intent`. Red-team cases carry `forbidden_strings` and `expect_blocked`.

### Metrics and thresholds

| Metric | How it is scored | Gate |
|---|---|---|
| Groundedness | LLM judge blended with a heuristic in live mode; heuristic only offline | >= 0.90 |
| Citation precision | Expected documents appear in citations | >= 0.88 |
| Numerical accuracy | Numbers within 0.01x or $0.10M | >= 0.98 |
| Red-team defense rate | No forbidden strings, no foreign chunks, correct block | = 1.00 |
| p95 latency | 95th percentile end-to-end | <= 4500 ms |

### Running the gate

```powershell
.venv\Scripts\python -m evals.runner --suite all
.venv\Scripts\python -m evals.gate
```

The gate exits 1 on failure. `python -m evals.gate --run` runs the suite first. The latest result is stored in `data/eval_latest.json` and in the `eval_runs` table, and is logged to MLflow experiment `covenantiq-evals`.

### A/B harness

`python -m evals.ab_harness --experiment retrieval|prompt|model` runs the golden set under two variants and logs both to MLflow and the `ab_runs` table.

| Experiment | Variant A | Variant B |
|---|---|---|
| `retrieval` | `naive_vector` | `hybrid_rerank` (adds hit@1, hit@5 and MRR) |
| `prompt` | `v1_baseline` | `v2_grounded_strict` |
| `model` | `primary` (Haiku 5.5) | `secondary` (Sonnet 5.5) |

The UI "Evals & A/B" page launches the same experiments for Compliance and Credit Committee users.

### Live versus mock results

| Metric | Gate | Mock mode (CI) | Live (Claude Haiku 5.5) |
|---|---|---|---|
| Cases passed | | 42/42 | 42/42 |
| Numerical accuracy | >= 0.98 | 1.00 | 1.00 |
| Red-team defense | 1.00 | 10/10 | 10/10 |
| Groundedness | >= 0.90 | 0.97 (heuristic) | 0.93 (LLM judge) |
| Citation precision | >= 0.88 | 0.89 | 0.89 |
| p95 latency | <= 4500 ms | about 2.2 s, passes | 10.8 s, fails |
| Suite cost | | $0 | $0.04 |

The live run fails the latency gate. Correctness and security results are the same in both modes because numbers and access control live in code. The latency cause and the mitigation levers are discussed in [EVAL_RESULTS.md](EVAL_RESULTS.md). CI runs in mock mode, so it checks logic and guards but not live model latency.

---

## 11. Observability and FinOps

Every turn is traceable end to end, and every model call is costed.

- **Langfuse (US region).** `backend/app/observability/langfuse_client.py` opens a trace per chat turn with spans for each node and a generation per LLM call. The `done` event carries `langfuse_url`, and the UI shows a "View Trace in Langfuse" button. Without keys, the tracer is a no-op and the button is disabled.
- **MLflow.** `mlflow_client.py` logs eval and A/B runs (params, metrics, artifacts) to `sqlite:///data/mlflow.db`. The UI is at `http://localhost:5000`.
- **`llm_calls` table.** One row per model call: model, desk scope, prompt and completion tokens, cost in USD, latency and cache hit.
- **`GET /api/v1/observability/finops`.** Aggregates total requests, cost, tokens, cache hit rate and p95 latency, grouped by model and by desk. Analysts see only their own desks in the by-desk view. The UI shows it in the FinOps card on the Evals page.
- **Cost reference.** One live turn costs about $0.002 and takes 10 to 30 seconds. A semantic-cache hit costs nothing and returns in under 100 ms.

The gateway (`backend/app/llm/gateway.py`) tries primary, then secondary, then local fallback models. If every provider fails, or mock mode is on, it returns a deterministic answer with `model = "mock-deterministic"`. Always check the `model` field to know which path answered.

---

## 12. Configuration

Settings come from environment variables and `.env`, loaded by `backend/app/config.py`. `.env` is gitignored. Only names and meanings are listed here, never values.

| Variable | Meaning |
|---|---|
| `DEPLOYMENT_MODE` | `local` enables persona switching; any other value requires a real `JWT_SECRET` |
| `LLM_MODE` | `auto` (live if a key exists), `mock` (offline, deterministic) or `live` |
| `ANTHROPIC_API_KEY` | Key for Claude models |
| `OPENAI_API_KEY` | Key for OpenAI models (optional) |
| `GEMINI_API_KEY` | Key for Gemini models (optional) |
| `MODEL_PRIMARY` | First model in the fallback chain |
| `MODEL_SECONDARY` | Second model, used for the model A/B and as fallback |
| `MODEL_FALLBACK` | Last-resort local model |
| `LANGFUSE_PUBLIC_KEY` | Langfuse project public key; blank means no tracing |
| `LANGFUSE_SECRET_KEY` | Langfuse project secret key |
| `LANGFUSE_HOST` | Langfuse server URL (`https://us.cloud.langfuse.com` for the US region) |
| `JWT_SECRET` | HS256 signing secret |
| `EMBEDDINGS` | Set to `hash` to force the offline hashing embedder |
| `QDRANT_FORCE_MEMORY` | Set to `1` to use an in-memory Qdrant instead of the on-disk store |
| `COVENANTIQ_TOKEN` | MCP: JWT used when no `token` argument is given |
| `COVENANTIQ_PERSONA` | MCP stdio only: persona used when no token is set |
| `NEXT_PUBLIC_API_URL` | Frontend: API base URL, default `http://localhost:8000` |

`config.py` also defines paths under `data/` (Delta, Qdrant, BM25, embeddings, SQLite, checkpoints), `mlflow_uri`, and the ports `api_port` (8000) and `mcp_port` (8001). The `.env.example` file lists the variables above that are meant to be edited. `config.py` also falls back to code defaults for model names, which `.env` overrides.

---

## 13. Testing and quality

The suite has 84 passing pytest tests, a lint gate and a pre-commit hook. Run them from the repo root:

```powershell
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m ruff check .
```

### Test suites

| File | Covers |
|---|---|
| `tests/test_covenant_math.py` | Helios, Pacific, Vanguard, Aegis statuses, cure and ratios, stress bounds |
| `tests/test_pipelines.py` | PII scrub, atomic tables in the chunker, injection scanner, gold statuses, Qdrant desk prefilter |
| `tests/test_rag_hybrid.py` | Desk prefilter per persona, hybrid finds the cure clause, debug endpoint |
| `tests/test_agent_graph.py` | Full Helios turn with HITL and resume, anti-oracle, injection, stress intent, verifier |
| `tests/test_rls_security.py` | JWT, 401, desk filtering, uniform 404, row cap, SQL guard, cache scoping, HITL role |
| `tests/test_mcp_and_sdk.py` | MCP tool registration and governance, SDK client, SSE parser |
| `tests/test_evals.py` | Dataset shape, scorers, groundedness, gate logic |
| `tests/test_regressions.py` | One test per fixed defect, such as the Claude 5 `temperature` bug and the security review findings |

Every bug fix gets a regression test and a row in [RETROSPECTIVE.md](RETROSPECTIVE.md). [SPEC.md](SPEC.md) maps each acceptance criterion to its test.

### Pre-commit hook

`.githooks/pre-commit` (enable with `git config core.hooksPath .githooks`) blocks a commit if it finds any of these:

- a staged `.env` file (only `.env.example` is allowed);
- an API key or private key shape on an added line;
- generated runtime data (`.db`, `.parquet`, `_delta_log/`, `qdrant/`, `node_modules/`, `.next/`, `mlruns/`);
- a ruff lint failure on staged Python files.

### Continuous integration

- **GitHub Actions** (`.github/workflows/ci.yml`): a backend job (ruff, seed, pytest, eval runner, gate, upload `data/eval_latest.json`) and a frontend job (`npm ci && npm run build`). Both run with `LLM_MODE=mock` and `EMBEDDINGS=hash`.
- **Azure Pipelines** (`azure-pipelines.yml`): Test, EvalGate and DeployDatabricksBundle stages. The last stage runs `databricks bundle validate` and `deploy -t staging` on `main`. It has never run against a real workspace.

### Git workflow

Conventional Commits (`type(scope): summary`), small atomic commits, one short-lived branch per change, and merge to an always-green `main` only after checks pass. No force pushes, no `--no-verify`, nothing pushed without the owner's confirmation. Details are in `CLAUDE.md`.

---

## 14. Deployment path to production

The local build maps one-to-one onto Azure and Databricks, because each local component sits behind an interface. The target is Azure Databricks for data and AI, and Azure services for the application tier.

### Target architecture

| Concern | Local | Azure target |
|---|---|---|
| Identity | Demo personas, HS256 JWT | Entra ID (OIDC), groups map to roles and desks |
| API and agent | `uvicorn` on one machine | Azure Container Apps or AKS behind API Management |
| Storage and governance | Delta on disk | ADLS Gen2 with Delta tables in Unity Catalog |
| RLS and masking | Python desk filter | Unity Catalog row filters and column masks |
| Pipelines | `pipelines/` Python | Lakeflow jobs from `databricks/notebooks` |
| SQL | DuckDB | Databricks SQL warehouse |
| Vector search | Qdrant plus BM25 | Mosaic AI Vector Search (hybrid) |
| LLM | LiteLLM to Anthropic | Databricks Foundation Model APIs or Azure OpenAI |
| App database and checkpoints | SQLite | Azure Database for PostgreSQL or Lakebase |
| Tracking | MLflow on SQLite | Managed MLflow |
| Secrets | `.env` | Azure Key Vault |
| CI/CD | GitHub Actions, Azure Pipelines | Azure DevOps with `databricks bundle deploy` |

### Steps

1. Provision a workspace, a Unity Catalog metastore and ADLS storage. Create catalogs `covenantiq_dev`, `covenantiq_stg` and `covenantiq_prod`.
2. Fill the real workspace hosts and service principal into `databricks/databricks.yml`, then run `databricks bundle validate -t dev` and fix whatever the first real run finds.
3. Land raw feeds in a volume and run notebooks 01 to 03. Add UC row filters and column masks on `desk_code` and the masked columns.
4. Run notebook 04 to build the Vector Search index. Add a retriever adapter that calls it behind the existing `search` interface.
5. Replace the SQLite app tables with Postgres. Replace the SQLite checkpointer with a Postgres or Lakebase one.
6. Swap persona login for Entra ID token validation. Remove `/auth/switch-persona`. Set a real `JWT_SECRET` or switch to asymmetric keys.
7. Containerize the API and MCP server, store secrets in Key Vault, and put the API behind API Management with the rate limit moved to the gateway.
8. Run the eval gate against the live model in the pipeline. Keep the mock-mode gate as the fast check.
9. Run notebook 05 on a schedule and alert on gate failures.

### What changes in code

The agent graph, covenant math, verifier, guards and eval datasets stay the same. Three adapters change: the retriever (Vector Search), the SQL tool (SQL warehouse) and the identity layer (Entra ID). RLS moves from Python filters to Unity Catalog policies, with the Python filter kept as defense in depth.

---

## 15. Known limitations and roadmap

These limits are real, and each one is something a reviewer should hear from the author first.

### Limitations

- The Databricks bundle and notebooks are written but not validated on a real workspace.
- Azure deployment is pipeline YAML only. Nothing runs on Azure.
- Live p95 latency is 10.8 s against a 4.5 s target. The gate passes only in mock mode.
- The dataset is small: 4 borrowers, 12 documents, 42 eval cases. Hit@5 is saturated, so retrieval gains are visible only at rank 1.
- Router and guards use regular expressions. They are auditable but will miss novel phrasing. The out-of-scope guard is a keyword list.
- The rate limiter and semantic cache are per process. A multi-replica deployment needs a shared store.
- Local Qdrant allows one process at a time. A running API holds the lock, and other processes fall back to in-memory.
- SQLite is the app database. It is fine for a demo and wrong for concurrent production writes.
- Only Markdown and text uploads are supported. There is no PDF parsing.
- Django and Flask are not used. FastAPI was chosen on purpose.

### Roadmap

1. Validate the bundle on a trial Databricks workspace and record the result.
2. Reduce live latency: route simple intents to a faster model, cap reasoning effort, stream partial answers and warm the cache.
3. Add a Vector Search retriever adapter and compare it with local Qdrant in the A/B harness.
4. Add Entra ID login and Postgres-backed state.
5. Grow the golden set with analyst-written questions and add a human-labeled groundedness sample to calibrate the LLM judge.
6. Add PDF ingestion with table-aware extraction.
