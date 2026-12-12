"use client";
import { useEffect, useMemo, useState } from "react";
import { Plug, Terminal } from "lucide-react";
import { api, errMsg, ApiError } from "@/lib/api";
import { usePersona } from "@/lib/persona";
import type { JsonSchemaProp, McpTool } from "@/lib/types";
import { Card, CopyButton, ErrorBox } from "@/components/ui";

const CLAUDE_DESKTOP = JSON.stringify({
  mcpServers: { covenantiq: { command: "python", args: ["-m", "mcp_server.server", "--stdio"], env: { COVENANTIQ_PERSONA: "maya" } } },
}, null, 2);
const VSCODE = JSON.stringify({ servers: { covenantiq: { type: "http", url: "http://127.0.0.1:8001/mcp" } } }, null, 2);
const SDK = `from smbc_ai_sdk import CovenantIQClient

client = CovenantIQClient(base_url="http://localhost:8000")
client.login("maya")
print(client.list_borrowers())
print(client.get_covenant_status("BRW-001"))
print(client.run_stress_test("BRW-001", ebitda_shock_pct=-10, rate_shock_bps=100))
print(client.chat("What is Vanguard BioSystems' current Net Leverage?"))`;

const ptype = (p: JsonSchemaProp): string => (Array.isArray(p.type) ? p.type.find((t) => t !== "null") : p.type) || p.anyOf?.find((a) => a.type && a.type !== "null")?.type || "string";

export default function McpPage() {
  const { persona, epoch } = usePersona();
  const [tools, setTools] = useState<McpTool[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [sel, setSel] = useState<string>("");
  const [vals, setVals] = useState<Record<string, string>>({});
  const [result, setResult] = useState<{ ok: boolean; status?: number; body: unknown } | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!persona) return;
    api.mcpTools().then((t) => { setTools(t); setErr(null); setSel((s) => s || t[0]?.name || ""); }).catch((e) => setErr(errMsg(e)));
    setResult(null);
  }, [persona, epoch]);

  const tool = useMemo(() => tools.find((t) => t.name === sel), [tools, sel]);
  useEffect(() => { setVals({}); setResult(null); }, [sel]);

  const exec = async () => {
    if (!tool) return;
    const props = tool.input_schema?.properties ?? {};
    const args: Record<string, unknown> = {};
    for (const [k, p] of Object.entries(props)) {
      const raw = vals[k];
      if (raw === undefined || raw === "") continue;
      const t = ptype(p);
      args[k] = t === "number" || t === "integer" ? Number(raw) : t === "boolean" ? raw === "true" : raw;
    }
    setBusy(true);
    try { setResult({ ok: true, body: (await api.mcpExecute(tool.name, args)).result }); }
    catch (e) { setResult({ ok: false, status: e instanceof ApiError ? e.status : undefined, body: errMsg(e) }); }
    setBusy(false);
  };

  const is404 = result && !result.ok && result.status === 404;
  return (
    <div className="space-y-4">
      <div className="grid gap-4 lg:grid-cols-[320px_1fr]">
        <Card title="MCP tools" icon={<Plug className="h-3.5 w-3.5" />}>
          <ErrorBox error={err} />
          <ul className="space-y-1">
            {tools.map((t) => (
              <li key={t.name}><button onClick={() => setSel(t.name)} className={`w-full text-left rounded px-2 py-1.5 border ${sel === t.name ? "border-brand bg-brand-light" : "border-slate-200 hover:bg-slate-50"}`}>
                <div className="font-mono text-xs font-semibold">{t.name}</div><div className="text-[11px] text-slate-500 line-clamp-2">{t.description}</div></button></li>
            ))}
          </ul>
          {tool && <details className="mt-3"><summary className="text-xs cursor-pointer text-slate-500">input_schema</summary>
            <pre className="text-[11px] bg-slate-50 border rounded p-2 overflow-auto">{JSON.stringify(tool.input_schema, null, 2)}</pre></details>}
        </Card>

        <Card title={tool ? `Execute: ${tool.name}` : "Execute tool"} right={persona && <span className="font-mono">as {persona.persona_id} ({persona.role})</span>}>
          {!tool && <p className="text-sm text-slate-500">Select a tool.</p>}
          {tool && (
            <div className="space-y-3">
              <p className="text-sm text-slate-600">{tool.description}</p>
              <div className="grid gap-2 sm:grid-cols-2">
                {Object.entries(tool.input_schema?.properties ?? {}).map(([k, p]) => {
                  const req = tool.input_schema.required?.includes(k);
                  return (
                    <label key={k} className="text-xs">
                      <span className="font-mono font-semibold">{k}</span>{req && <span className="text-red-600"> *</span>} <span className="text-slate-400">({ptype(p)})</span>
                      {p.enum ? (
                        <select className="input mt-0.5" value={vals[k] ?? ""} onChange={(e) => setVals({ ...vals, [k]: e.target.value })}><option value="">-</option>{p.enum.map((o) => <option key={String(o)}>{String(o)}</option>)}</select>
                      ) : ptype(p) === "boolean" ? (
                        <select className="input mt-0.5" value={vals[k] ?? ""} onChange={(e) => setVals({ ...vals, [k]: e.target.value })}><option value="">-</option><option>true</option><option>false</option></select>
                      ) : (
                        <input className="input mt-0.5 font-mono" type={ptype(p) === "number" || ptype(p) === "integer" ? "number" : "text"} placeholder={p.default !== undefined ? String(p.default) : p.description ?? ""}
                          value={vals[k] ?? ""} onChange={(e) => setVals({ ...vals, [k]: e.target.value })} />
                      )}
                      {p.description && <span className="text-[10px] text-slate-400 block">{p.description}</span>}
                    </label>
                  );
                })}
              </div>
              <button className="btn-primary" disabled={busy} onClick={exec}><Terminal className="h-4 w-4" />{busy ? "Executing…" : "Execute Tool as Active Persona"}</button>
              {result && (is404 ? (
                <div className="rounded border border-slate-300 bg-slate-50 p-3 text-sm">
                  <div className="font-semibold">404: Resource not found or not accessible.</div>
                  <p className="text-xs text-slate-500 mt-1">Uniform anti-oracle response: a missing borrower and a borrower outside your desk entitlements are indistinguishable by design.</p>
                </div>
              ) : (
                <div className={`rounded border ${result.ok ? "border-slate-200" : "border-red-200"}`}>
                  <div className="flex items-center px-2 py-1 border-b text-[11px] bg-slate-50"><span className={result.ok ? "text-emerald-700" : "text-red-700"}>{result.ok ? "result" : `error ${result.status ?? ""}`}</span>
                    <span className="ml-auto"><CopyButton text={JSON.stringify(result.body, null, 2)} /></span></div>
                  <pre className="text-[11px] font-mono p-2 overflow-auto max-h-96">{typeof result.body === "string" ? result.body : JSON.stringify(result.body, null, 2)}</pre>
                </div>
              ))}
            </div>
          )}
        </Card>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <Snippet title="Claude Desktop config (stdio)" text={CLAUDE_DESKTOP} />
        <Snippet title="VS Code mcp.json (streamable HTTP)" text={VSCODE} />
        <Snippet title="smbc_ai_sdk (Python)" text={SDK} />
      </div>
    </div>
  );
}

function Snippet({ title, text }: { title: string; text: string }) {
  return (
    <Card title={title} right={<CopyButton text={text} />}>
      <pre className="text-[11px] font-mono bg-slate-900 text-slate-100 rounded p-3 overflow-auto">{text}</pre>
    </Card>
  );
}
