import type * as T from "./types";

export const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
const BASE = `${API_URL}/api/v1`;
const TOKEN_KEY = "covenantiq_token";
const PERSONA_KEY = "covenantiq_persona";

export const getToken = (): string | null =>
  typeof window === "undefined" ? null : window.localStorage.getItem(TOKEN_KEY);
export const getStoredPersona = (): T.Persona | null => {
  if (typeof window === "undefined") return null;
  try { const s = window.localStorage.getItem(PERSONA_KEY); return s ? (JSON.parse(s) as T.Persona) : null; } catch { return null; }
};
export function storeSession(token: string, persona: T.Persona) {
  window.localStorage.setItem(TOKEN_KEY, token);
  window.localStorage.setItem(PERSONA_KEY, JSON.stringify(persona));
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) { super(message); this.status = status; }
}

function authHeaders(extra: Record<string, string> = {}): Record<string, string> {
  const t = getToken();
  return { ...(t ? { Authorization: `Bearer ${t}` } : {}), ...extra };
}

async function parseError(r: Response): Promise<ApiError> {
  let msg = `${r.status} ${r.statusText}`;
  try {
    const j = await r.json();
    if (j?.detail) msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
  } catch { /* ignore */ }
  return new ApiError(r.status, msg);
}

export async function req<R>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<R> {
  const headers = authHeaders(init.json !== undefined ? { "Content-Type": "application/json" } : {});
  let r: Response;
  try {
    r = await fetch(`${BASE}${path}`, {
      ...init, headers: { ...headers, ...(init.headers as Record<string, string> | undefined) },
      body: init.json !== undefined ? JSON.stringify(init.json) : init.body,
    });
  } catch {
    throw new ApiError(0, "Backend unreachable. Is the API running on " + API_URL + "?");
  }
  if (!r.ok) throw await parseError(r);
  return (await r.json()) as R;
}

export const errMsg = (e: unknown): string => (e instanceof Error ? e.message : String(e));

export const api = {
  health: () => req<T.Health>("/health"),
  personas: () => req<T.Persona[]>("/auth/personas"),
  switchPersona: (persona_id: string) =>
    req<{ token: string; persona: T.Persona }>("/auth/switch-persona", { method: "POST", json: { persona_id } }),
  hitlPending: () => req<T.HitlRow[]>("/hitl/pending"),
  hitlDecide: (id: string, decision: "APPROVED" | "REJECTED", comment: string) =>
    req<T.HitlDecision>(`/hitl/${encodeURIComponent(id)}/decide`, { method: "POST", json: { decision, comment } }),
  borrowers: () => req<T.Borrower[]>("/borrowers"),
  lakehouseSummary: () => req<T.LakehouseSummary>("/lakehouse/summary"),
  lakehouseTable: (layer: string, table: string, limit = 50) =>
    req<T.TableData>(`/lakehouse/${layer}/${table}?limit=${limit}`),
  ragDebug: (query: string, top_k = 5) => req<T.RagDebug>("/rag/debug", { method: "POST", json: { query, top_k } }),
  job: (id: string) => req<T.Job>(`/jobs/${id}`),
  upload: async (file: File, desk_code: string, doc_type: string, borrower_id?: string) => {
    const fd = new FormData();
    fd.append("file", file); fd.append("desk_code", desk_code); fd.append("doc_type", doc_type);
    if (borrower_id) fd.append("borrower_id", borrower_id);
    let r: Response;
    try { r = await fetch(`${BASE}/documents/upload`, { method: "POST", headers: authHeaders(), body: fd }); }
    catch { throw new ApiError(0, "Backend unreachable."); }
    if (!r.ok) throw await parseError(r);
    return (await r.json()) as { job_id: string };
  },
  evalsLatest: () => req<T.EvalLatest>("/evals/latest"),
  evalsRun: (suite: "golden" | "redteam" | "all") =>
    req<{ job_id: string }>("/evals/run", { method: "POST", json: { suite } }),
  abTest: (experiment: string) => req<T.AbResult>("/evals/ab-test", { method: "POST", json: { experiment } }),
  finops: () => req<T.Finops>("/observability/finops"),
  mcpTools: () => req<T.McpTool[]>("/mcp/tools"),
  mcpExecute: (tool: string, args: Record<string, unknown>) =>
    req<{ result: unknown }>("/mcp/execute", { method: "POST", json: { tool, args } }),
};

export async function pollJob(id: string, onUpdate: (j: T.Job) => void, intervalMs = 1000, maxMs = 600000): Promise<T.Job> {
  const start = Date.now();
  for (;;) {
    const j = await api.job(id);
    onUpdate(j);
    if (j.status === "done" || j.status === "failed") return j;
    if (Date.now() - start > maxMs) throw new Error("Job polling timed out");
    await new Promise((res) => setTimeout(res, intervalMs));
  }
}

export interface ChatHandlers { onEvent: (event: string, data: any) => void } // eslint-disable-line @typescript-eslint/no-explicit-any

/** POST /chat and parse the SSE stream (event:/data: lines) from the fetch ReadableStream. */
export async function streamChat(
  message: string, thread_id: string | undefined, onEvent: ChatHandlers["onEvent"], signal?: AbortSignal,
): Promise<void> {
  let r: Response;
  try {
    r = await fetch(`${BASE}/chat`, {
      method: "POST", signal,
      headers: authHeaders({ "Content-Type": "application/json", Accept: "text/event-stream" }),
      body: JSON.stringify({ message, thread_id }),
    });
  } catch (e) {
    if ((e as Error).name === "AbortError") return;
    throw new ApiError(0, "Backend unreachable. Is the API running on " + API_URL + "?");
  }
  if (!r.ok) throw await parseError(r);
  if (!r.body) throw new Error("No response stream");
  const reader = r.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  const flush = (block: string) => {
    let ev = "message"; const data: string[] = [];
    for (const line of block.split(/\r?\n/)) {
      if (line.startsWith("event:")) ev = line.slice(6).trim();
      else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
    }
    if (!data.length) return;
    const raw = data.join("\n");
    try { onEvent(ev, JSON.parse(raw)); } catch { onEvent(ev, raw); }
  };
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    const parts = buf.split(/\r?\n\r?\n/);
    buf = parts.pop() ?? "";
    parts.forEach(flush);
  }
  if (buf.trim()) flush(buf);
}
