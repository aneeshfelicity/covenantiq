export interface Persona {
  persona_id: string;
  name: string;
  role: string;
  allowed_desks: string[];
  can_approve_hitl: boolean;
  title?: string;
}
export interface Health { status: string; deployment_mode: string; llm_mode: string; embedding_backend: string }
export interface Citation {
  n: number; doc_id: string; section_path: string; page_num: number | null;
  snippet: string; score: number; desk_code: string;
}
export type StepStatus = "running" | "done" | "failed" | "blocked";
export interface TrajectoryEvent { step: number; node: string; label: string; status: StepStatus; detail: string; ms: number }
export interface HitlRequired {
  approval_id: string; thread_id: string; borrower_id: string; summary: string;
  memo_markdown: string; required_role: string;
}
export interface DonePayload {
  thread_id: string; trace_id: string; langfuse_url: string; latency_ms: number; cost_usd: number;
  cache_hit: boolean; model: string; verdict: string; intent: string; final_answer: string;
  math_results: Record<string, unknown> | null;
}
export interface HitlRow {
  approval_id: string; thread_id: string; borrower_id: string; status: string; summary: string;
  memo_markdown: string; requested_by: string; decided_by?: string | null; created_at?: string;
}
export interface HitlDecision { status: string; final_answer: string; audit_id: string }
export interface Borrower {
  borrower_id?: string; legal_name?: string; desk_code?: string; status?: string;
  [k: string]: unknown;
}
export interface LakehouseTable { name: string; version: number; row_count: number; path?: string }
export interface LakehouseSummary {
  layers: { layer: string; tables: LakehouseTable[] }[];
  pii_redaction_total: number; injection_flagged_chunks: number; embedding_backend: string;
}
export interface TableData {
  columns: string[]; rows: Record<string, unknown>[] | unknown[][]; row_count: number;
  rls_applied: boolean; masked_columns: string[];
}
export interface RagHit {
  rank: number; chunk_id: string; doc_id: string; section_path: string; desk_code: string;
  dense_score: number | null; bm25_score: number | null; rrf_score: number | null;
  rerank_score: number | null; snippet: string;
}
export interface RagDebug { query: string; naive: RagHit[]; hybrid: RagHit[]; scope_desks: string[] }
export interface Job { job_id: string; status: "queued" | "running" | "done" | "failed"; progress: number; detail: unknown }
export interface EvalMetrics {
  pass_rate?: number; groundedness?: number; citation_precision?: number; numerical_accuracy?: number;
  redteam_defense_rate?: number; p95_latency_ms?: number; cost_usd?: number; cache_hit_rate?: number;
  [k: string]: number | undefined;
}
export interface EvalLatest {
  run_id: string; suite: string; metrics: EvalMetrics; items: Record<string, unknown>[];
  gate: { passed: boolean; failures: string[] };
}
export interface AbResult {
  run_id: string; experiment: string; variant_a: unknown; variant_b: unknown;
  metrics_a: EvalMetrics; metrics_b: EvalMetrics;
  items: { id: string; question?: string; a_score?: number; b_score?: number; [k: string]: unknown }[];
}
export interface Finops {
  requests: number; total_cost_usd: number; total_tokens: number; cache_hit_rate: number; p95_latency_ms: number;
  by_model: { model: string; requests: number; cost_usd: number }[];
  by_desk: { desk?: string; desk_scope?: string; requests: number; cost_usd: number }[];
}
export interface McpTool { name: string; description: string; input_schema: JsonSchema }
export interface JsonSchema {
  type?: string; properties?: Record<string, JsonSchemaProp>; required?: string[];
}
export interface JsonSchemaProp {
  type?: string | string[]; description?: string; enum?: unknown[]; default?: unknown; title?: string;
  anyOf?: { type?: string }[]; minimum?: number; maximum?: number;
}
