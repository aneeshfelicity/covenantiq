"use client";
import { useCallback, useEffect, useRef, useState } from "react";
// Approval/PendingList below use useState too
import { BadgeCheck, Ban, CheckCircle2, Circle, ExternalLink, FileText, Loader2, Send, X, XCircle, Clock, Sparkles, ListChecks } from "lucide-react";
import { api, errMsg, streamChat } from "@/lib/api";
import { usePersona } from "@/lib/persona";
import type { Citation, DonePayload, HitlDecision, HitlRequired, HitlRow, TrajectoryEvent } from "@/lib/types";
import { Card, Chip, ErrorBox, fmt } from "@/components/ui";
import { Markdown } from "@/components/Markdown";

const PROMPTS = [
  "Audit Helios Grid Energy Q3 covenants, calculate exact equity cure, and draft a waiver escalation memo.",
  "What is Vanguard BioSystems' current Net Leverage?",
  "Will Vanguard BioSystems breach its Q1 FY2027 step-down?",
  "Run a stress test on Helios: EBITDA -10% and rates +100bps.",
  "Summarize Pacific Meridian Q3 filing footnotes and any approvals requested.",
];

const NODES: { key: string; label: string; match: RegExp }[] = [
  { key: "router", label: "Router", match: /router|guard/i },
  { key: "sql", label: "SQL / Math", match: /sql|math|credit/i },
  { key: "rag", label: "RAG", match: /rag|policy|retriev/i },
  { key: "synth", label: "Synthesizer", match: /synth/i },
  { key: "verifier", label: "Verifier", match: /verif/i },
  { key: "hitl", label: "HITL", match: /hitl|escalat/i },
];

interface Turn {
  id: number; question: string; answer: string; streaming: boolean; error: string | null;
  trajectory: TrajectoryEvent[]; citations: Citation[]; hitl: HitlRequired | null;
  done: DonePayload | null; decision: HitlDecision | null;
}

export default function CopilotPage() {
  const { persona, epoch, offline } = usePersona();
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [cite, setCite] = useState<Citation | null>(null);
  const [pending, setPending] = useState<HitlRow[]>([]);
  const [pendErr, setPendErr] = useState<string | null>(null);
  const threadRef = useRef<string | undefined>(undefined);
  const endRef = useRef<HTMLDivElement>(null);
  const abortRef = useRef<AbortController | null>(null);

  const loadPending = useCallback(async () => {
    if (!persona) return;
    try { setPending(await api.hitlPending()); setPendErr(null); } catch (e) { setPendErr(errMsg(e)); }
  }, [persona]);
  useEffect(() => { loadPending(); }, [loadPending, epoch]);
  useEffect(() => { endRef.current?.scrollIntoView({ behavior: "smooth" }); }, [turns]);

  const patch = (id: number, f: (t: Turn) => Partial<Turn>) =>
    setTurns((ts) => ts.map((t) => (t.id === id ? { ...t, ...f(t) } : t)));

  const send = async (q: string) => {
    if (!q.trim() || busy || !persona) return;
    const id = Date.now();
    setTurns((ts) => [...ts, { id, question: q, answer: "", streaming: true, error: null, trajectory: [], citations: [], hitl: null, done: null, decision: null }]);
    setInput(""); setBusy(true);
    const ac = new AbortController(); abortRef.current = ac;
    try {
      await streamChat(q, threadRef.current, (ev, d) => {
        if (ev === "trajectory") patch(id, (t) => ({ trajectory: [...t.trajectory, d as TrajectoryEvent] }));
        else if (ev === "citations") patch(id, () => ({ citations: Array.isArray(d) ? (d as Citation[]) : [] }));
        else if (ev === "token") patch(id, (t) => ({ answer: t.answer + (d?.text ?? "") }));
        else if (ev === "hitl_required") { patch(id, () => ({ hitl: d as HitlRequired })); loadPending(); }
        else if (ev === "done") {
          const dn = d as DonePayload; threadRef.current = dn.thread_id;
          patch(id, (t) => ({ done: dn, answer: t.answer || dn.final_answer || "" }));
        } else if (ev === "error") patch(id, () => ({ error: d?.detail ?? "Unknown error" }));
      }, ac.signal);
    } catch (e) { patch(id, () => ({ error: errMsg(e) })); }
    patch(id, () => ({ streaming: false }));
    setBusy(false);
  };

  const last = turns[turns.length - 1];
  const onCite = (t: Turn) => (n: number) => { const c = t.citations.find((x) => x.n === n); if (c) setCite(c); };

  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_380px]">
      <div className="space-y-4">
        <Card title="Demo Quick Prompts" icon={<Sparkles className="h-3.5 w-3.5" />}>
          <div className="flex flex-wrap gap-2">
            {PROMPTS.map((p) => (
              <button key={p} className="btn text-left !text-xs" disabled={busy || offline || !persona} onClick={() => send(p)}>{p}</button>
            ))}
          </div>
        </Card>

        <Card title="Credit & Compliance Copilot" className="min-h-[420px]">
          <div className="space-y-5">
            {turns.length === 0 && <p className="text-sm text-slate-500">Ask about covenants, stress tests, policies or filings. Answers are RLS-scoped to {persona?.name ?? "the active persona"}.</p>}
            {turns.map((t) => (
              <div key={t.id} className="space-y-2">
                <div className="ml-auto max-w-[85%] rounded-lg bg-brand text-white px-3 py-2 text-sm w-fit">{t.question}</div>
                <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2">
                  {t.answer ? <Markdown text={t.answer} onCite={onCite(t)} /> : t.streaming ? <span className="text-sm text-slate-500 inline-flex items-center gap-2"><Loader2 className="h-4 w-4 animate-spin" />Working…</span> : null}
                  {t.streaming && t.answer && <span className="inline-block w-1.5 h-4 bg-brand animate-pulse align-middle" />}
                  {t.error && <div className="mt-2"><ErrorBox error={t.error} /></div>}
                  {t.hitl && <HitlCard h={t.hitl} decision={t.decision} onDecided={(d) => { patch(t.id, () => ({ decision: d })); loadPending(); }} />}
                  {t.done && <AnswerFooter d={t.done} />}
                </div>
              </div>
            ))}
            <div ref={endRef} />
          </div>
          <form className="mt-4 flex gap-2" onSubmit={(e) => { e.preventDefault(); send(input); }}>
            <input className="input" placeholder="Ask CovenantIQ…" value={input} onChange={(e) => setInput(e.target.value)} disabled={busy} />
            <button className="btn-primary" disabled={busy || !input.trim() || offline || !persona}><Send className="h-4 w-4" />Send</button>
          </form>
        </Card>

        <PendingList rows={pending} err={pendErr} canApprove={!!persona?.can_approve_hitl} onChange={loadPending} />
      </div>

      <aside className="space-y-4">
        <Stepper events={last?.trajectory ?? []} />
        {last?.done?.math_results && <MathCard m={last.done.math_results} />}
        {last && last.citations.length > 0 && (
          <Card title="Citations">
            <ul className="space-y-1">
              {last.citations.map((c) => (
                <li key={c.n}><button onClick={() => setCite(c)} className="text-left text-xs hover:underline"><span className="font-mono font-semibold text-brand">[{c.n}]</span> <span className="font-mono">{c.doc_id}</span> · {c.section_path}</button></li>
              ))}
            </ul>
          </Card>
        )}
      </aside>
      {cite && <CitationDrawer c={cite} onClose={() => setCite(null)} />}
    </div>
  );
}

function Stepper({ events }: { events: TrajectoryEvent[] }) {
  const state = NODES.map((n) => {
    const evs = events.filter((e) => n.match.test(e.node || e.label || ""));
    // a node name could match multiple regexes; prefer first node whose regex matches
    const own = evs.filter((e) => NODES.find((x) => x.match.test(e.node || e.label || ""))?.key === n.key);
    return { n, last: own[own.length - 1] };
  });
  return (
    <Card title="Agent Trajectory" icon={<ListChecks className="h-3.5 w-3.5" />}>
      <ol className="space-y-2">
        {state.map(({ n, last }, i) => {
          const s = last?.status;
          const icon = s === "done" ? <CheckCircle2 className="h-5 w-5 text-emerald-600" />
            : s === "running" ? <Loader2 className="h-5 w-5 text-brand animate-spin" />
            : s === "failed" || s === "blocked" ? <XCircle className="h-5 w-5 text-red-600" />
            : <Circle className="h-5 w-5 text-slate-300" />;
          return (
            <li key={n.key} className="flex gap-2">
              <div className="flex flex-col items-center">{icon}{i < NODES.length - 1 && <div className="w-px flex-1 bg-slate-200 mt-1" />}</div>
              <div className={`flex-1 pb-1 ${s === "blocked" || s === "failed" ? "text-red-700" : ""}`}>
                <div className="flex items-center gap-2 text-sm font-medium">{n.label}
                  {last && <span className="font-mono text-[10px] text-slate-500">{fmt(last.ms, 0)} ms</span>}
                  {s === "blocked" && <Chip tone="red">BLOCKED</Chip>}
                </div>
                {last?.detail && <div className="text-xs text-slate-500 break-words">{last.detail}</div>}
              </div>
            </li>
          );
        })}
      </ol>
    </Card>
  );
}

function flatten(o: unknown, prefix = "", depth = 0, out: [string, unknown][] = []): [string, unknown][] {
  if (o && typeof o === "object" && depth < 3) {
    for (const [k, v] of Object.entries(o as Record<string, unknown>)) flatten(v, prefix ? `${prefix}.${k}` : k, depth + 1, out);
  } else out.push([prefix, o]);
  return out;
}

function MathCard({ m }: { m: Record<string, unknown> }) {
  const rows = flatten(m);
  return (
    <Card title="Math results (deterministic)">
      <div className="max-h-72 overflow-auto">
        <table className="tbl"><thead><tr><th>Metric</th><th>Value</th></tr></thead>
          <tbody>{rows.map(([k, v]) => <tr key={k}><td className="font-mono">{k}</td><td className="font-mono">{fmt(v)}</td></tr>)}</tbody></table>
      </div>
    </Card>
  );
}

function AnswerFooter({ d }: { d: DonePayload }) {
  const ok = /pass|ok|approved|verified/i.test(d.verdict || "");
  return (
    <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-slate-200 pt-2 text-[11px]">
      {d.langfuse_url
        ? <a className="btn !py-0.5 !px-2 !text-[11px]" href={d.langfuse_url} target="_blank" rel="noreferrer"><ExternalLink className="h-3 w-3" />View Trace in Langfuse</a>
        : <button className="btn !py-0.5 !px-2 !text-[11px]" disabled title="Langfuse not configured"><ExternalLink className="h-3 w-3" />View Trace in Langfuse</button>}
      <Chip>{d.model || "model n/a"}</Chip>
      <Chip>{fmt(d.latency_ms, 0)} ms</Chip>
      <Chip>${Number(d.cost_usd ?? 0).toFixed(4)}</Chip>
      <Chip tone={d.cache_hit ? "green" : "slate"}>{d.cache_hit ? "cache hit" : "cache miss"}</Chip>
      <Chip tone={ok ? "green" : "amber"}>verdict: {d.verdict}</Chip>
    </div>
  );
}

function HitlCard({ h, decision, onDecided }: { h: HitlRequired; decision: HitlDecision | null; onDecided: (d: HitlDecision) => void }) {
  return (
    <div className="mt-3">
      <Approval id={h.approval_id} borrower={h.borrower_id} summary={h.summary} memo={h.memo_markdown} required={h.required_role} decision={decision} onDecided={onDecided} />
    </div>
  );
}

function Approval(p: { id: string; borrower: string; summary: string; memo: string; required: string; decision: HitlDecision | null; onDecided: (d: HitlDecision) => void }) {
  const { persona } = usePersona();
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const can = !!persona?.can_approve_hitl;
  const decide = async (d: "APPROVED" | "REJECTED") => {
    setBusy(true); setErr(null);
    try { p.onDecided(await api.hitlDecide(p.id, d, comment)); } catch (e) { setErr(errMsg(e)); }
    setBusy(false);
  };
  return (
    <div className="rounded-md border-2 border-amber-300 bg-amber-50 p-3">
      <div className="flex items-center gap-2 text-sm font-semibold text-amber-900"><Clock className="h-4 w-4" />Human-in-the-loop approval required
        <span className="ml-auto font-mono text-[11px] font-normal">{p.id} · {p.borrower}</span></div>
      {p.summary && <p className="text-xs text-amber-900 mt-1">{p.summary}</p>}
      <div className="mt-2 max-h-64 overflow-auto rounded border border-amber-200 bg-white p-2"><Markdown text={p.memo} /></div>
      {p.decision ? (
        <div className="mt-2 rounded border border-emerald-300 bg-emerald-50 p-2">
          <div className="text-sm font-semibold text-emerald-800 flex items-center gap-1"><BadgeCheck className="h-4 w-4" />Decision: {p.decision.status}</div>
          <Markdown text={p.decision.final_answer} />
          <div className="text-[11px] text-slate-500">Audit id: <span className="font-mono">{p.decision.audit_id}</span></div>
        </div>
      ) : (
        <div className="mt-2 space-y-2">
          <input className="input" placeholder="Decision comment (optional)" value={comment} onChange={(e) => setComment(e.target.value)} />
          <div className="flex gap-2">
            <span title={can ? "" : `Requires ${p.required || "CREDIT_COMMITTEE_APPROVER"}`}>
              <button className="btn-primary" disabled={!can || busy} onClick={() => decide("APPROVED")}><CheckCircle2 className="h-4 w-4" />Approve</button>
            </span>
            <span title={can ? "" : `Requires ${p.required || "CREDIT_COMMITTEE_APPROVER"}`}>
              <button className="btn" disabled={!can || busy} onClick={() => decide("REJECTED")}><Ban className="h-4 w-4" />Reject</button>
            </span>
            {!can && <span className="text-[11px] text-slate-500 self-center">Requires CREDIT_COMMITTEE_APPROVER</span>}
          </div>
          <ErrorBox error={err} />
        </div>
      )}
    </div>
  );
}

function PendingList({ rows, err, canApprove, onChange }: { rows: HitlRow[]; err: string | null; canApprove: boolean; onChange: () => void }) {
  const open = rows.filter((r) => /pending/i.test(r.status));
  const [sel, setSel] = useState<string | null>(null);
  const [decisions, setDecisions] = useState<Record<string, HitlDecision>>({});
  const cur = open.find((r) => r.approval_id === sel) ?? (sel ? rows.find((r) => r.approval_id === sel) : undefined);
  return (
    <Card title="Pending approvals" right={<span className="font-mono">{open.length}</span>}>
      <ErrorBox error={err} />
      {!err && open.length === 0 && <p className="text-sm text-slate-500">No pending approvals{canApprove ? "" : " visible to you"}.</p>}
      <ul className="divide-y divide-slate-100">
        {open.map((r) => (
          <li key={r.approval_id} className="py-1.5 flex items-center gap-2 text-xs">
            <span className="font-mono">{r.approval_id}</span><Chip>{r.borrower_id}</Chip>
            <span className="truncate text-slate-600">{r.summary}</span>
            <button className="btn !py-0.5 ml-auto" onClick={() => setSel(sel === r.approval_id ? null : r.approval_id)}>{sel === r.approval_id ? "Hide" : "Review"}</button>
          </li>
        ))}
      </ul>
      {cur && <div className="mt-3"><Approval id={cur.approval_id} borrower={cur.borrower_id} summary={cur.summary} memo={cur.memo_markdown} required="CREDIT_COMMITTEE_APPROVER"
        decision={decisions[cur.approval_id] ?? null} onDecided={(d) => { setDecisions((x) => ({ ...x, [cur.approval_id]: d })); onChange(); }} /></div>}
    </Card>
  );
}

function CitationDrawer({ c, onClose }: { c: Citation; onClose: () => void }) {
  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/30" onClick={onClose}>
      <div className="w-full max-w-md bg-white h-full shadow-xl p-4 overflow-auto" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center gap-2 mb-3"><FileText className="h-4 w-4 text-brand" /><h2 className="font-semibold">Citation [{c.n}]</h2>
          <button className="ml-auto" onClick={onClose} aria-label="Close"><X className="h-5 w-5" /></button></div>
        <dl className="text-sm grid grid-cols-[100px_1fr] gap-y-1.5">
          <dt className="text-slate-500">doc_id</dt><dd className="font-mono">{c.doc_id}</dd>
          <dt className="text-slate-500">section</dt><dd className="font-mono break-words">{c.section_path}</dd>
          <dt className="text-slate-500">page</dt><dd className="font-mono">{c.page_num ?? "-"}</dd>
          <dt className="text-slate-500">desk</dt><dd><Chip>{c.desk_code}</Chip></dd>
          <dt className="text-slate-500">score</dt><dd className="font-mono">{fmt(c.score, 3)}</dd>
        </dl>
        <div className="mt-3 rounded border border-slate-200 bg-slate-50 p-3 text-sm whitespace-pre-wrap">{c.snippet}</div>
      </div>
    </div>
  );
}
