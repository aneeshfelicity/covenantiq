"use client";
import { useCallback, useEffect, useState, type DragEvent } from "react";
import { ArrowRight, Database, Layers, Search, ShieldAlert, UploadCloud } from "lucide-react";
import { api, errMsg, pollJob } from "@/lib/api";
import { usePersona } from "@/lib/persona";
import type { Borrower, Job, LakehouseSummary, RagDebug, RagHit, TableData } from "@/lib/types";
import { Card, Chip, ErrorBox, Progress, StatusPill, fmt } from "@/components/ui";

const LAYER_CLS: Record<string, string> = { bronze: "border-amber-400 bg-amber-50", silver: "border-slate-400 bg-slate-50", gold: "border-yellow-500 bg-yellow-50" };

export default function LakehousePage() {
  const { persona, epoch } = usePersona();
  const [sum, setSum] = useState<LakehouseSummary | null>(null);
  const [sumErr, setSumErr] = useState<string | null>(null);
  const [borrowers, setBorrowers] = useState<Borrower[] | null>(null);
  const [bErr, setBErr] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!persona) return;
    api.lakehouseSummary().then((s) => { setSum(s); setSumErr(null); }).catch((e) => setSumErr(errMsg(e)));
    api.borrowers().then((b) => { setBorrowers(b); setBErr(null); }).catch((e) => { setBorrowers(null); setBErr(errMsg(e)); });
  }, [persona]);
  useEffect(() => { load(); }, [load, epoch]);

  return (
    <div className="space-y-4">
      <Card title="Medallion pipeline: Bronze → Silver → Gold" icon={<Layers className="h-3.5 w-3.5" />}
        right={sum && <span className="font-mono">embeddings: {sum.embedding_backend}</span>}>
        <ErrorBox error={sumErr} />
        {!sum && !sumErr && <p className="text-sm text-slate-500">Loading…</p>}
        {sum && (
          <>
            <div className="flex flex-wrap items-stretch gap-2">
              {sum.layers.map((l, i) => (
                <div key={l.layer} className="flex items-center gap-2">
                  <div className={`rounded-lg border-2 p-3 min-w-[240px] ${LAYER_CLS[l.layer.toLowerCase()] || "border-slate-300"}`}>
                    <div className="font-semibold uppercase text-xs tracking-wide mb-1">{l.layer}</div>
                    <ul className="space-y-0.5">
                      {l.tables.map((t) => (
                        <li key={t.name} className="flex justify-between gap-3 text-[11px] font-mono"><span>{t.name}</span><span className="text-slate-500">v{t.version} · {t.row_count} rows</span></li>
                      ))}
                    </ul>
                  </div>
                  {i < sum.layers.length - 1 && <ArrowRight className="h-5 w-5 text-slate-400" />}
                </div>
              ))}
            </div>
            <div className="mt-3 flex gap-3 text-sm">
              <span className="rounded bg-emerald-50 border border-emerald-200 px-2 py-1">PII redactions: <b className="font-mono">{sum.pii_redaction_total}</b></span>
              <span className="rounded bg-red-50 border border-red-200 px-2 py-1 inline-flex items-center gap-1"><ShieldAlert className="h-3.5 w-3.5" />Injection-flagged chunks: <b className="font-mono">{sum.injection_flagged_chunks}</b></span>
            </div>
          </>
        )}
      </Card>

      <div className="grid gap-4 xl:grid-cols-2">
        <TableBrowser sum={sum} />
        <Card title="Borrower covenant status" right={borrowers && <span>{borrowers.length} borrowers visible under your entitlements</span>}>
          <ErrorBox error={bErr} />
          <div className="text-xs text-slate-500 mb-2">{borrowers ? `${borrowers.length} borrower${borrowers.length === 1 ? "" : "s"} visible under your entitlements` : ""}</div>
          <div className="grid gap-2 sm:grid-cols-2">
            {borrowers?.map((b, i) => (
              <div key={String(b.borrower_id ?? i)} className="rounded border border-slate-200 p-3">
                <div className="flex justify-between items-start gap-2"><div className="text-sm font-semibold">{String(b.legal_name ?? b.borrower_id)}</div><StatusPill status={String(b.status ?? b.covenant_status ?? "")} /></div>
                <div className="font-mono text-[11px] text-slate-500">{String(b.borrower_id ?? "")} · {String(b.desk_code ?? "")}</div>
                <div className="mt-2 grid grid-cols-2 gap-x-3 text-xs font-mono">
                  {Object.entries(b).filter(([k, v]) => typeof v === "number" && !/id$/.test(k)).slice(0, 8).map(([k, v]) => (
                    <div key={k} className="flex justify-between"><span className="text-slate-500">{k}</span><span>{fmt(v)}</span></div>
                  ))}
                </div>
              </div>
            ))}
          </div>
        </Card>
      </div>

      <RagInspector />
      <Uploader />
    </div>
  );
}

function TableBrowser({ sum }: { sum: LakehouseSummary | null }) {
  const { epoch } = usePersona();
  const [sel, setSel] = useState("");
  const [data, setData] = useState<TableData | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const opts = sum?.layers.flatMap((l) => l.tables.map((t) => `${l.layer}/${t.name}`)) ?? [];
  useEffect(() => { if (!sel && opts.length) setSel(opts[0]); }, [opts, sel]);
  useEffect(() => {
    if (!sel) return;
    const [layer, table] = sel.split("/");
    setLoading(true);
    api.lakehouseTable(layer, table).then((d) => { setData(d); setErr(null); }).catch((e) => { setData(null); setErr(errMsg(e)); }).finally(() => setLoading(false));
  }, [sel, epoch]);
  const cell = (r: Record<string, unknown> | unknown[], c: string, j: number) => (Array.isArray(r) ? r[j] : (r as Record<string, unknown>)[c]);
  return (
    <Card title="Table browser" icon={<Database className="h-3.5 w-3.5" />}>
      <div className="flex flex-wrap items-center gap-2 mb-2">
        <select className="input !w-auto" value={sel} onChange={(e) => setSel(e.target.value)}>{opts.map((o) => <option key={o}>{o}</option>)}</select>
        {data && <><Chip tone={data.rls_applied ? "amber" : "slate"}>rls_applied: {String(data.rls_applied)}</Chip>
          {data.masked_columns.map((m) => <Chip key={m} tone="red">masked: {m}</Chip>)}
          <span className="text-xs text-slate-500 font-mono">{data.row_count} rows</span></>}
      </div>
      <ErrorBox error={err} />
      {loading && <p className="text-sm text-slate-500">Loading…</p>}
      {data && (
        <div className="max-h-96 overflow-auto border border-slate-200 rounded">
          <table className="tbl"><thead><tr>{data.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
            <tbody>{data.rows.map((r, i) => <tr key={i}>{data.columns.map((c, j) => <td key={c} className="font-mono max-w-[260px] truncate" title={fmt(cell(r, c, j))}>{fmt(cell(r, c, j))}</td>)}</tr>)}</tbody></table>
        </div>
      )}
    </Card>
  );
}

function HitTable({ title, hits }: { title: string; hits: RagHit[] }) {
  return (
    <div>
      <div className="text-sm font-semibold mb-1">{title}</div>
      <div className="overflow-x-auto border border-slate-200 rounded">
        <table className="tbl"><thead><tr><th>#</th><th>doc / section</th><th>dense</th><th>bm25</th><th>rrf</th><th>rerank</th></tr></thead>
          <tbody>{hits.map((h) => (
            <tr key={h.chunk_id} title={h.snippet}><td className="font-mono">{h.rank}</td>
              <td><div className="font-mono">{h.doc_id}</div><div className="text-slate-500 max-w-[220px] truncate">{h.section_path}</div></td>
              <td className="font-mono">{fmt(h.dense_score, 3)}</td><td className="font-mono">{fmt(h.bm25_score, 3)}</td>
              <td className="font-mono">{fmt(h.rrf_score, 4)}</td><td className="font-mono font-semibold">{fmt(h.rerank_score, 3)}</td></tr>))}</tbody></table>
      </div>
    </div>
  );
}

function RagInspector() {
  const { epoch } = usePersona();
  const [q, setQ] = useState("What is the equity cure right for Helios?");
  const [res, setRes] = useState<RagDebug | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { setRes(null); }, [epoch]);
  const run = async () => { setBusy(true); try { setRes(await api.ragDebug(q)); setErr(null); } catch (e) { setErr(errMsg(e)); } setBusy(false); };
  return (
    <Card title="RAG Inspector: Naive vs Hybrid + Rerank" icon={<Search className="h-3.5 w-3.5" />}>
      <form className="flex gap-2 mb-3" onSubmit={(e) => { e.preventDefault(); run(); }}>
        <input className="input" value={q} onChange={(e) => setQ(e.target.value)} />
        <button className="btn-primary" disabled={busy || !q.trim()}>{busy ? "Searching…" : "Inspect"}</button>
      </form>
      <ErrorBox error={err} />
      {res && (
        <>
          <div className="text-xs text-slate-500 mb-2">Scope desks: {res.scope_desks.map((d) => <Chip key={d}>{d}</Chip>)}</div>
          <div className="grid gap-4 lg:grid-cols-2"><HitTable title="Naive vector" hits={res.naive} /><HitTable title="Hybrid (dense + BM25 → RRF → rerank)" hits={res.hybrid} /></div>
        </>
      )}
    </Card>
  );
}

function Uploader() {
  const { persona } = usePersona();
  const [over, setOver] = useState(false);
  const [desk, setDesk] = useState("");
  const [docType, setDocType] = useState("BORROWER_FILING");
  const [borrower, setBorrower] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const desks = persona?.allowed_desks ?? [];
  useEffect(() => { if (desks.length && !desks.includes(desk)) setDesk(desks[0]); }, [desks, desk]);
  const onDrop = (e: DragEvent) => { e.preventDefault(); setOver(false); const f = e.dataTransfer.files?.[0]; if (f) setFile(f); };
  const go = async () => {
    if (!file) return; setErr(null); setJob(null);
    try {
      const { job_id } = await api.upload(file, desk, docType, borrower || undefined);
      await pollJob(job_id, setJob);
    } catch (e) { setErr(errMsg(e)); }
  };
  return (
    <Card title="Async document upload" icon={<UploadCloud className="h-3.5 w-3.5" />}>
      <div onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)} onDrop={onDrop}
        className={`rounded-lg border-2 border-dashed p-6 text-center text-sm ${over ? "border-brand bg-brand-light" : "border-slate-300"}`}>
        {file ? <span className="font-mono">{file.name}</span> : "Drag & drop a .md / .txt filing here, or"}{" "}
        <label className="text-brand underline cursor-pointer">browse<input type="file" className="hidden" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>
      </div>
      <div className="mt-3 flex flex-wrap gap-2 items-center">
        <select className="input !w-auto" value={desk} onChange={(e) => setDesk(e.target.value)}>{desks.map((d) => <option key={d}>{d}</option>)}</select>
        <select className="input !w-auto" value={docType} onChange={(e) => setDocType(e.target.value)}>
          {["BORROWER_FILING", "CREDIT_AGREEMENT", "POLICY"].map((d) => <option key={d}>{d}</option>)}</select>
        <input className="input !w-40" placeholder="borrower_id (opt.)" value={borrower} onChange={(e) => setBorrower(e.target.value)} />
        <button className="btn-primary" disabled={!file || !desk || job?.status === "running" || job?.status === "queued"} onClick={go}>Upload &amp; ingest</button>
      </div>
      {job && <div className="mt-3 space-y-1"><Progress value={job.progress} />
        <div className="text-xs font-mono">{job.job_id} · {job.status} · {job.progress}%</div>
        {job.detail ? <pre className="text-[11px] bg-slate-50 border rounded p-2 overflow-auto">{typeof job.detail === "string" ? job.detail : JSON.stringify(job.detail, null, 1)}</pre> : null}</div>}
      <div className="mt-2"><ErrorBox error={err} /></div>
    </Card>
  );
}
