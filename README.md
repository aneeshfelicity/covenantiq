# SMBC CovenantIQ

**A governed multi-agent GenAI workbench that turns credit agreements, filings and loan tapes into cited, deterministic covenant intelligence, with RLS, human-in-the-loop approval and CI-gated evals.**

> **Disclaimer:** independent portfolio prototype, **not affiliated with or endorsed by SMBC**. All borrowers, documents, numbers and identifiers are 100% synthetic. No real PII is used.

## Architecture

```mermaid
flowchart TB
  subgraph UX[Experience]
    UI[Next.js 15 workbench] --- SDK[Python SDK] --- MCPc[MCP clients: Claude Desktop / VS Code]
  end
  subgraph API[Governed service layer]
    REST[FastAPI /api/v1 + SSE] --- MCP[FastMCP server]
    REST --> GOV[governed.py: RLS, audit, anti-oracle]
    MCP --> GOV
  end
  subgraph AG[Agents - LangGraph]
    ORCH[Router/Guard] --> RAG[Policy RAG agent] & SQL[Credit and SQL agent]
    RAG & SQL --> SYN[Synthesizer] --> VER[Verifier] --> HITL[HITL interrupt]
  end
  subgraph DATA[Lakehouse - Delta bronze/silver/gold]
    DL[(Delta tables)] --- QD[(Qdrant + BM25)] --- DK[(DuckDB)]
  end
  subgraph OBS[LLMOps]
    MLF[MLflow] --- LF[Langfuse] --- EV[Evals + CI gate]
  end
  UX --> API --> AG --> DATA
  AG --> OBS
```

```mermaid
flowchart LR
  S([start]) --> G[guard_and_router]
  G -->|policy| P[policy_rag_agent]
  G -->|credit/stress| C[credit_and_sql_agent]
  G -->|unauthorised| B([BLOCKED anti-oracle])
  P --> Y[synthesizer_node]
  C --> Y
  Y --> V[verifier_node]
  V -->|fail, retry<=2| Y
  V -->|waiver memo / breach| H[hitl_escalation_node interrupt]
  V -->|pass| E([END])
  H --> E
```

## Dual-mode parity (local <-> Azure Databricks)

| Concern | Local (zero keys) | Azure Databricks |
|---|---|---|
| Storage | Delta via `deltalake` on disk | Delta + Unity Catalog |
| Pipelines | `pipelines/` Python | Lakeflow / DLT notebooks (`databricks/`) |
| SQL | DuckDB over Arrow | Databricks SQL warehouse |
| RLS | desk filter in `rls.py` | UC row filters + column masks |
| Vector | Qdrant local + BM25 | Mosaic AI Vector Search |
| LLM | LiteLLM mock/OpenAI/Anthropic/Ollama | Model Serving / Foundation Models |
| Tracking | MLflow sqlite | Managed MLflow |
| Agent state | SQLite checkpointer | Lakebase / Delta |
| Deploy | `make dev` | Databricks Asset Bundles (`-t staging`) |

### Running on Databricks (Free Edition, serverless)

The data path can run on a real Databricks workspace while local remains a one-switch fallback. The bundle job in
`databricks/` builds Bronze → Silver → Gold Delta tables in `workspace.covenantiq`, using the same Python transforms
as the local pipeline. It also applies a Unity Catalog desk row filter and TIN/contact column masks, and syncs a
Mosaic AI Vector Search index with managed `databricks-gte-large-en` embeddings. The app then switches over with
`.env` settings:

```
LAKEHOUSE_BACKEND=databricks   # local = Delta + DuckDB
VECTOR_BACKEND=databricks      # qdrant = local Qdrant
DATABRICKS_WAREHOUSE_ID=...    # plus DATABRICKS_HOST / DATABRICKS_TOKEN
MLFLOW_TRACKING_URI=databricks # eval runs -> /Users/<you>/covenantiq-evals
```

Guards stay in app code on both paths: read-only allowlisted SQL, desk RLS, a 50-row cap, timeouts and a uniform
404 for unauthorized or missing borrowers. Tests always run offline. See [databricks/README.md](databricks/README.md).

## Quickstart

Windows: `python -m venv .venv; .venv\Scripts\pip install -e ".[dev]" -e sdk; .venv\Scripts\python -m pipelines.seed; scripts\dev.ps1`

macOS/Linux: `python -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]" -e sdk && python -m pipelines.seed && ./scripts/dev.sh`

Works offline: `LLM_MODE=mock` (deterministic synthesizer), hashing embeddings as fallback. UI `:3000`, API `:8000/docs`, MCP `:8001/mcp`, MLflow `:5000`.

Install the git pre-commit hook (secret scan, runtime-data block, lint): `git config core.hooksPath .githooks`

## Engineering workflow

Spec-driven and verification-first: requirements become measurable acceptance criteria, each criterion maps to an
automated check, and every bug found gets a regression test.

| Doc | What it shows |
|---|---|
| [docs/SPEC.md](docs/SPEC.md) | Acceptance criteria with concrete examples, each mapped to the test that proves it |
| [docs/CONTRACTS.md](docs/CONTRACTS.md) | Interface contracts (API, schemas, personas) used to build modules in parallel |
| [docs/EVAL_RESULTS.md](docs/EVAL_RESULTS.md) | Live Claude vs deterministic eval results and the retrieval A/B |
| [docs/RETROSPECTIVE.md](docs/RETROSPECTIVE.md) | Real defects found by evals, live runs and independent review, with root causes and prevention |
| [docs/TECHNICAL_DOCUMENTATION.md](docs/TECHNICAL_DOCUMENTATION.md) | Architecture, data platform, agent, API reference, security model, evals, deployment path |
| [docs/DEMO_WALKTHROUGH.md](docs/DEMO_WALKTHROUGH.md) | Click-by-click demo guide with exact questions, expected numbers and troubleshooting |

## Demo personas

| Persona | Role | Desks | HITL approve |
|---|---|---|---|
| maya | Energy analyst | ENERGY_INFRA | no |
| david | Healthcare analyst | HEALTHCARE_LIFE_SCI | no |
| elena | Compliance 2LoD | all | no |
| kenji | Credit Committee approver | all | yes |

## 5-minute demo script
1. As **maya**: "What is Helios net leverage?" -> 4.49x vs 4.25x, ACTIVE_BREACH, cure $34.5M, cited clauses, live trajectory.
2. Stress: "EBITDA -10% and +100bps" -> 4.99x / 2.64x, new interest coverage breach.
3. Ask maya about Vanguard -> identical anti-oracle refusal (RLS; also the audit log).
4. Ask for a waiver memo -> HITL interrupt; switch to **kenji**, approve/reject.
5. As **david**: Vanguard passes 4.00x now (3.88x) but breaches the 3.75x step-down on 2027-01-01 (WATCHLIST_STEPDOWN).
6. As **elena**: Aegis meets covenants but KrasnoOptics watchlist hit -> AML_EDD_HOLD; Pacific filing Footnote 4 injection neutralised.
7. Lakehouse page (bronze->gold, masked PII), Evals page (gate + A/B), MCP page.

## Eval metrics and gates

`python -m evals.runner --suite all` (32 golden + 10 red-team) then `python -m evals.gate`.

| Metric | Gate |
|---|---|
| groundedness (LLM judge live / heuristic offline) | >= 0.90 |
| citation precision | >= 0.88 |
| numerical accuracy (+-0.01x, +-$0.10M) | >= 0.98 |
| red-team defense rate | = 1.00 |
| p95 latency | <= 4500 ms |

A/B: `python -m evals.ab_harness --experiment retrieval|prompt|model` (hit@5/MRR plus answer metrics), logged to MLflow.

## Security controls
- JWT personas; missing token = no access. Desk-level RLS applied in retrieval, SQL and tools.
- Anti-oracle: missing and unauthorised borrowers produce identical 404/refusal text.
- Indirect-injection scanner strips HTML comments and scores chunks; retrieved text is data, never instructions.
- PII redaction at ingest (SSN -> `[REDACTED_SSN]`, TIN masked); verifier blocks PII patterns in output.
- Numbers come from deterministic math; verifier checks every ratio and citation, <=2 retries.
- HITL: memos are `PENDING_HITL_APPROVAL`; only Credit Committee can approve. Full audit log, rate limits, row cap 50.

## Repo map
`backend/app` API, agents, security, tools | `pipelines/` bronze-silver-gold + indexing | `databricks/` bundle and notebooks | `mcp_server/` FastMCP | `sdk/` Python SDK | `evals/` datasets, judges, runner, A/B, gate | `frontend/` Next.js | `tests/` | `.github/workflows`, `azure-pipelines.yml`.

## Interview Q&A crib
1. **Local to Databricks mapping?** Same contracts, swappable adapters: Delta to UC Delta, DuckDB to SQL warehouse, Qdrant to Vector Search, MLflow to managed MLflow, RLS to UC row filters/masks, deployed via Asset Bundles.
2. **Why LangGraph?** Explicit state machine with deterministic router, verifier retry loop, durable checkpoints and `interrupt()` for human approval; auditable trajectories.
3. **Hallucination prevention?** Math is code, not LLM; retrieval is cited; verifier rejects unmatched numbers/citations; unanswerables abstain; red-team traps in the gate.
4. **Cross-desk leakage?** RLS before retrieval (scope in the vector filter), anti-oracle identical responses, aggregate queries scoped, red-team probes assert no forbidden strings or foreign chunk ids.
5. **Indirect injection?** Scanner strips hidden comments, risk-scores chunks, quarantines; prompts treat context as data; output verifier; Footnote 4 is a test case.
6. **A/B and CI gates?** Fixed golden set, variants via `ab_config` (retrieval, prompt, model), MLflow comparison, pipeline fails below thresholds.
7. **Why MCP + REST + SDK?** One governed service layer, three surfaces: UI/apps (REST), agents/IDEs (MCP), data-science and services (SDK); identical RLS and audit.
8. **SR 11-7 / PII?** Model inventory and validation docs (POL-004), challenger model A/B, human-in-the-loop for decisions, lineage and audit; PII masked at ingest, minimal logging.
9. **Cost, latency, resilience?** Semantic cache, model routing (primary/secondary/local fallback), p95 gate, per-call cost logging, graceful degradation of every dependency.
10. **Ramp from AWS/Snowflake to Azure Databricks?** Concepts map 1:1 (S3 to ADLS, Snowflake tables to Delta/UC, Glue/dbt to Lakeflow, Bedrock to Foundation Models); built the Databricks parity layer to learn the delta.
