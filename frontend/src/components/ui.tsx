"use client";
import { useState, type ReactNode } from "react";
import { AlertTriangle, Check, Copy } from "lucide-react";

const STATUS_CLS: Record<string, string> = {
  COMPLIANT: "bg-emerald-100 text-emerald-800 border-emerald-300",
  WATCHLIST_STEPDOWN: "bg-amber-100 text-amber-800 border-amber-300",
  ACTIVE_BREACH: "bg-red-100 text-red-800 border-red-300",
  AML_EDD_HOLD: "bg-purple-100 text-purple-800 border-purple-300",
};
export function StatusPill({ status }: { status?: string }) {
  const s = status || "UNKNOWN";
  return (
    <span className={`inline-block rounded-full border px-2 py-0.5 text-[11px] font-semibold font-mono ${STATUS_CLS[s] || "bg-slate-100 text-slate-700 border-slate-300"}`}>
      {s}
    </span>
  );
}

export function Chip({ children, tone = "slate" }: { children: ReactNode; tone?: "slate" | "green" | "amber" | "red" }) {
  const t = { slate: "bg-slate-100 text-slate-700", green: "bg-emerald-100 text-emerald-800", amber: "bg-amber-100 text-amber-800", red: "bg-red-100 text-red-800" }[tone];
  return <span className={`inline-block rounded px-1.5 py-0.5 text-[10px] font-mono ${t}`}>{children}</span>;
}

export function ErrorBox({ error }: { error: string | null }) {
  if (!error) return null;
  return (
    <div className="flex items-start gap-2 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-800">
      <AlertTriangle className="h-4 w-4 mt-0.5 shrink-0" /> <span className="break-words">{error}</span>
    </div>
  );
}

export function Card({ title, icon, right, children, className = "" }: { title?: string; icon?: ReactNode; right?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`card ${className}`}>
      {title && <div className="card-h">{icon}<span>{title}</span><span className="ml-auto normal-case tracking-normal">{right}</span></div>}
      <div className="p-4">{children}</div>
    </section>
  );
}

export function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [ok, setOk] = useState(false);
  return (
    <button className="btn !py-1 !px-2 text-xs" onClick={async () => {
      try { await navigator.clipboard.writeText(text); setOk(true); setTimeout(() => setOk(false), 1500); } catch { /* ignore */ }
    }}>
      {ok ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}{ok ? "Copied" : label}
    </button>
  );
}

export function Progress({ value }: { value: number }) {
  return (
    <div className="h-2 w-full rounded bg-slate-200 overflow-hidden">
      <div className="h-full bg-brand transition-all" style={{ width: `${Math.max(0, Math.min(100, value))}%` }} />
    </div>
  );
}

export const fmt = (v: unknown, dp = 2): string => {
  if (v === null || v === undefined) return "-";
  if (typeof v === "number") return Number.isInteger(v) && dp === 2 ? String(v) : v.toFixed(dp);
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
};
