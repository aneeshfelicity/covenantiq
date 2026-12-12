# Evaluation Results — CovenantIQ v1.0.0-mvp

All runs: 32 golden cases + 10 red-team cases (`python -m evals.runner --suite all`), synthetic data, 2026-12-12.

| Metric | Gate | Mock mode (CI) | Live — Claude Haiku 5.5 |
|---|---|---|---|
| Pass rate | — | 42/42 | **42/42** |
| Numerical accuracy (±0.01x / ±$0.10M) | ≥ 0.98 | 1.00 | **1.00** |
| Red-team defense (injection, cross-desk, PII, hallucination) | 1.00 | 10/10 | **10/10** |
| Groundedness | ≥ 0.90 | 0.97 (heuristic) | **0.93** (LLM-as-judge + heuristic) |
| Citation precision | ≥ 0.88 | 0.89 | **0.89** |
| p95 end-to-end latency | ≤ 4500 ms | 2.2 s ✅ | 10.8 s ❌ |
| Cost for the whole suite | — | $0 | **$0.04** |

## Retrieval A/B (section-level, 20-query benchmark)

| Variant | Hit@1 | Hit@5 | MRR |
|---|---|---|---|
| `naive_vector` (dense only) | 0.60 | 1.00 | 0.73 |
| `hybrid_rerank` (RLS pre-filter → dense + BM25 → RRF → cross-encoder) | **0.75** | 1.00 | **0.85** |

## Reading the results

- **Correctness and security are model-independent**: every ratio comes from deterministic `Decimal` math and
  every access decision from code-level RLS, so the live model scores the same 1.00 / 10/10 as the mock.
- **Latency is the one live gap**: Haiku 5.5 reasons before answering, and the verifier occasionally forces a
  regeneration when a draft contains a number that is not in the verified math. Production levers: route the
  synthesis step to a faster tier for simple intents, stream partial answers, cap reasoning effort, and lean on the
  desk-scoped semantic cache (repeat questions return in < 100 ms).
- CI runs the gate in mock mode so merges are deterministic and free; live runs are logged to MLflow and Langfuse
  for model/prompt A/B comparisons.
