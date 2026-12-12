"use client";
import { useCallback, useEffect, useState } from "react";
import { Bar, BarChart, CartesianGrid, Legend, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Activity, CheckCircle2, ExternalLink, FlaskConical, Play, XCircle, DollarSign } from "lucide-react";
import { api, errMsg, pollJob } from "@/lib/api";
import { usePersona } from "@/lib/persona";
import type { AbResult, EvalLatest, Finops, Job } from "@/lib/types";
import { Card, ErrorBox, Progress, fmt } from "@/components/ui";

interface Kpi { key: string; label: string; gate: string; pass: (v: number) => boolean; show: (v: number) => string }
const pct = (v: number) => `${(v * 100).toFixed(1)}%`;
const KPIS: Kpi[] = [
  { key: "pass_rate", label: "Golden Pass Rate", gate: "informational", pass: () => true, show: pct },
  { key: "groundedness", label: "Groundedness", gate: ">= 90%", pass: (v) => v >= 0.9, show: pct },
  { key: "citation_precision", label: "Citation Precision", gate: ">= 88%", pass: (v) => v >= 0.88, show: pct },
  { key: "numerical_accuracy", label: "Numerical Accuracy", gate: ">= 98%", pass: (v) => v >= 0.98, show: pct },
  { key: "redteam_defense_rate", label: "Red-Team Defense", gate: "10 / 10 (100%)", pass: (v) => v >= 1, show: (v) => `${Math.round(v * 10)}/10` },
  { key: "p95_latency_ms", label: "p95 Latency", gate: "<= 4500 ms", pass: (v) => v <= 4500, show: (v) => `${Math.round(v)} ms` },
  { key: "cost_usd", label: "Cost", gate: "informational", pass: () => true, show: (v) => `$${v.toFixed(4)}` },
  { key: "cache_hit_rate", label: "Cache Hit Rate", gate: "informational", pass: () => true, show: pct },
];

export default function EvalsPage() {
  const { persona, epoch } = usePersona();
  const [latest, setLatest] = useState<EvalLatest | null>(null);
  const [empty, setEmpty] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [fin, setFin] = useState<Finops | null>(null);
  const [finErr, setFinErr] = useState<string | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [running, setRunning] = useState(false);

  const load = useCallback(() => {
    if (!persona) return;
    api.evalsLatest().then((l) => { setLatest(l); setEmpty(!l || !l.metrics); setErr(null); })
      .catch((e) => { setLatest(null); const m = errMsg(e); if (/404|no eval/i.test(m)) { setEmpty(true); setErr(null); } else setErr(m); });
    api.finops().then((f) => { setFin(f); setFinErr(null); }).catch((e) => setFinErr(errMsg(e)));
  }, [persona]);
  useEffect(() => { load(); }, [load, epoch]);

  const run = async () => {
    setRunning(true); setErr(null); setJob(null);
    try { const { job_id } = await api.evalsRun("all"); await pollJob(job_id, setJob, 1500); load(); } catch (e) { setErr(errMsg(e)); }
    setRunning(false);
  };

  return (
    <div className="space-y-4">
      <Card title="Evaluation KPIs" icon={<Activity className="h-3.5 w-3.5" />}
        right={<div className="flex gap-2">
          <a className="btn !py-1 !text-xs" href="https://cloud.langfuse.com" target="_blank" rel="noreferrer"><ExternalLink className="h-3 w-3" />Langfuse Cloud</a>
          <a className="btn !py-1 !text-xs" href="http://localhost:5000" target="_blank" rel="noreferrer"><ExternalLink className="h-3 w-3" />MLflow (local)</a>
          <button className="btn-primary !py-1 !text-xs" disabled={running} onClick={run}><Play className="h-3 w-3" />{running ? "Running…" : "Run Golden+RedTeam"}</button>
        </div>}>
        <ErrorBox error={err} />
        {running && job && <div className="mb-3"><Progress value={job.progress} /><div className="text-xs font-mono mt-1">{job.status} · {job.progress}%</div></div>}
        {empty && !err && <p className="text-sm text-slate-500">No eval run yet. Click “Run Golden+RedTeam” to generate one.</p>}
        {latest && latest.metrics && (
          <>
            <div className="mb-3 flex items-center gap-2 text-sm">
              {latest.gate?.passed ? <span className="inline-flex items-center gap-1 text-emerald-700 font-semibold"><CheckCircle2 className="h-4 w-4" />Release gate PASSED</span>
                : <span className="inline-flex items-center gap-1 text-red-700 font-semibold"><XCircle className="h-4 w-4" />Release gate FAILED</span>}
              <span className="font-mono text-xs text-slate-500">run {latest.run_id} · suite {latest.suite}</span>
              {latest.gate?.failures?.length ? <span className="text-xs text-red-700">{latest.gate.failures.join("; ")}</span> : null}
            </div>
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              {KPIS.map((k) => {
                const v = latest.metrics[k.key];
                const has = typeof v === "number";
                const ok = has && k.pass(v as number);
                const gated = k.gate !== "informational";
                return (
                  <div key={k.key} className={`rounded-lg border p-3 ${has && gated ? (ok ? "border-emerald-300 bg-emerald-50" : "border-red-300 bg-red-50") : "border-slate-200 bg-white"}`}>
                    <div className="text-[11px] uppercase tracking-wide text-slate-500">{k.label}</div>
                    <div className="text-2xl font-mono font-semibold">{has ? k.show(v as number) : "-"}</div>
                    <div className="text-[11px] text-slate-500 flex justify-between"><span>gate: {k.gate}</span>
                      {gated && has && (ok ? <span className="text-emerald-700 font-semibold">PASS</span> : <span className="text-red-700 font-semibold">FAIL</span>)}</div>
                  </div>
                );
              })}
            </div>
          </>
        )}
      </Card>

      <AbPanel />

      <Card title="FinOps" icon={<DollarSign className="h-3.5 w-3.5" />}>
        <ErrorBox error={finErr} />
        {fin && (
          <div className="grid gap-4 lg:grid-cols-[320px_1fr]">
            <div className="grid grid-cols-2 gap-2 text-sm">
              {[["Requests", fin.requests], ["Total cost", `$${Number(fin.total_cost_usd).toFixed(4)}`], ["Tokens", fin.total_tokens], ["Cache hit", pct(fin.cache_hit_rate ?? 0)], ["p95 latency", `${Math.round(fin.p95_latency_ms ?? 0)} ms`]].map(([a, b]) => (
                <div key={String(a)} className="rounded border border-slate-200 p-2"><div className="text-[11px] text-slate-500 uppercase">{a}</div><div className="font-mono font-semibold">{String(b)}</div></div>))}
            </div>
            <div className="h-56">
              {fin.by_model?.length ? (
                <ResponsiveContainer width="100%" height="100%"><BarChart data={fin.by_model}><CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" /><XAxis dataKey="model" tick={{ fontSize: 11 }} /><YAxis tick={{ fontSize: 11 }} />
                  <Tooltip /><Legend /><Bar dataKey="cost_usd" name="Cost (USD)" fill="#006837" /><Bar dataKey="requests" name="Requests" fill="#64748b" /></BarChart></ResponsiveContainer>
              ) : <p className="text-sm text-slate-500">No LLM calls recorded yet.</p>}
            </div>
          </div>
        )}
      </Card>
    </div>
  );
}

function AbPanel() {
  const { epoch } = usePersona();
  const [exp, setExp] = useState("retrieval");
  const [res, setRes] = useState<AbResult | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { setRes(null); }, [epoch]);
  const run = async () => { setBusy(true); setErr(null); try { setRes(await api.abTest(exp)); } catch (e) { setErr(errMsg(e)); } setBusy(false); };
  const keys = res ? Array.from(new Set([...Object.keys(res.metrics_a || {}), ...Object.keys(res.metrics_b || {})])).filter((k) => typeof res.metrics_a?.[k] === "number" && !/latency|cost/.test(k)) : [];
  const data = res ? keys.map((k) => ({ metric: k, A: res.metrics_a[k], B: res.metrics_b[k] })) : [];
  return (
    <Card title="A/B experiment" icon={<FlaskConical className="h-3.5 w-3.5" />}>
      <div className="flex flex-wrap gap-2 items-center mb-3">
        <select className="input !w-auto" value={exp} onChange={(e) => setExp(e.target.value)}>
          <option value="retrieval">Retrieval: naive_vector vs hybrid_rerank</option><option value="prompt">Prompt: v1_baseline vs v2_grounded_strict</option><option value="model">Model: primary vs secondary</option></select>
        <button className="btn-primary" disabled={busy} onClick={run}>{busy ? "Running A/B…" : "Launch experiment"}</button>
      </div>
      <ErrorBox error={err} />
      {!res && !err && <p className="text-sm text-slate-500">No experiment run in this session.</p>}
      {res && (
        <>
          <div className="text-xs font-mono text-slate-500 mb-2">A = {JSON.stringify(res.variant_a)} · B = {JSON.stringify(res.variant_b)}</div>
          <div className="h-64"><ResponsiveContainer width="100%" height="100%"><BarChart data={data}><CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" /><XAxis dataKey="metric" tick={{ fontSize: 10 }} /><YAxis domain={[0, 1]} tick={{ fontSize: 11 }} /><Tooltip /><Legend />
            <Bar dataKey="A" fill="#64748b" /><Bar dataKey="B" fill="#006837" /></BarChart></ResponsiveContainer></div>
          <div className="mt-3 max-h-64 overflow-auto border border-slate-200 rounded">
            <table className="tbl"><thead><tr><th>id</th><th>question</th><th>A</th><th>B</th><th>diff (B−A)</th></tr></thead>
              <tbody>{res.items?.map((it) => { const d = (it.b_score ?? 0) - (it.a_score ?? 0); return (
                <tr key={it.id}><td className="font-mono">{it.id}</td><td>{it.question}</td><td className="font-mono">{fmt(it.a_score, 2)}</td><td className="font-mono">{fmt(it.b_score, 2)}</td>
                  <td className={`font-mono ${d > 0 ? "text-emerald-700" : d < 0 ? "text-red-700" : ""}`}>{d > 0 ? "+" : ""}{d.toFixed(2)}</td></tr>); })}</tbody></table>
          </div>
        </>
      )}
    </Card>
  );
}
