"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { ShieldCheck, WifiOff, UserCheck, UserX } from "lucide-react";
import { usePersona } from "@/lib/persona";
import { Chip } from "./ui";

const TABS = [
  { href: "/", label: "Copilot" },
  { href: "/lakehouse", label: "Medallion & RAG" },
  { href: "/evals", label: "Evals & A/B" },
  { href: "/mcp", label: "MCP & SDK" },
];

export function TopBar() {
  const path = usePathname();
  const { persona, personas, switchPersona, offline, authError } = usePersona();
  const list = personas.length ? personas : persona ? [persona] : [];
  return (
    <>
      <header className="bg-slate-900 text-white">
        <div className="mx-auto max-w-[1600px] px-4 py-2 flex flex-wrap items-center gap-x-6 gap-y-2">
          <div className="flex items-center gap-2">
            <div className="h-8 w-8 rounded bg-brand grid place-items-center"><ShieldCheck className="h-5 w-5" /></div>
            <div className="leading-tight">
              <div className="font-semibold tracking-tight">CovenantIQ</div>
              <div className="text-[11px] text-slate-300">Corporate Credit &amp; Covenant Intelligence Workbench</div>
            </div>
          </div>
          <nav className="flex gap-1">
            {TABS.map((t) => {
              const active = t.href === "/" ? path === "/" : path.startsWith(t.href);
              return <Link key={t.href} href={t.href} className={`px-3 py-1.5 rounded text-sm ${active ? "bg-brand text-white" : "text-slate-300 hover:bg-slate-800"}`}>{t.label}</Link>;
            })}
          </nav>
          <div className="ml-auto flex flex-wrap items-center gap-2 text-xs">
            <span className="text-slate-400 uppercase tracking-wide text-[10px]">Live Persona / RLS</span>
            <select
              aria-label="Persona switcher"
              className="rounded bg-slate-800 border border-slate-600 px-2 py-1 text-sm"
              value={persona?.persona_id || ""}
              onChange={(e) => switchPersona(e.target.value)}
            >
              {!persona && <option value="">Signing in…</option>}
              {list.map((p) => <option key={p.persona_id} value={p.persona_id}>{p.name}</option>)}
            </select>
            {persona && (
              <>
                <span className="font-mono rounded bg-slate-700 px-1.5 py-0.5">{persona.role}</span>
                <span className="flex gap-1">{persona.allowed_desks.map((d) => <span key={d} className="rounded bg-emerald-900 text-emerald-200 px-1.5 py-0.5 font-mono text-[10px]">{d}</span>)}</span>
                {persona.can_approve_hitl
                  ? <span className="inline-flex items-center gap-1 rounded bg-emerald-600 px-1.5 py-0.5"><UserCheck className="h-3 w-3" />HITL approver</span>
                  : <span className="inline-flex items-center gap-1 rounded bg-slate-700 text-slate-300 px-1.5 py-0.5"><UserX className="h-3 w-3" />No HITL authority</span>}
              </>
            )}
          </div>
        </div>
      </header>
      {offline && (
        <div className="bg-red-600 text-white text-sm px-4 py-1.5 flex items-center gap-2 justify-center">
          <WifiOff className="h-4 w-4" /> Backend offline: GET /health failed. Start the API (default http://localhost:8000); this page retries automatically.
        </div>
      )}
      {!offline && authError && <div className="bg-amber-100 text-amber-900 text-sm px-4 py-1.5 text-center">Sign-in problem: {authError}</div>}
    </>
  );
}

export function Footer() {
  return <footer className="text-center text-xs text-slate-500 py-4">Prototype · synthetic data · not affiliated with SMBC</footer>;
}

// keep Chip import used for tree-shake-safe export
export { Chip };
