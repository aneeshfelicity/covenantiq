"use client";
import { Fragment, type ReactNode } from "react";

/** Tiny markdown renderer: headings, bold, inline code, lists, tables, and clickable [n] citations. */
function inline(text: string, onCite?: (n: number) => void, key = ""): ReactNode[] {
  const out: ReactNode[] = [];
  const re = /(\*\*[^*]+\*\*|`[^`]+`|\[\d+\])/g;
  let last = 0, m: RegExpExecArray | null, i = 0;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const tok = m[0];
    if (tok.startsWith("**")) out.push(<strong key={`${key}b${i}`}>{tok.slice(2, -2)}</strong>);
    else if (tok.startsWith("`")) out.push(<code key={`${key}c${i}`}>{tok.slice(1, -1)}</code>);
    else {
      const n = parseInt(tok.slice(1, -1), 10);
      out.push(onCite ? (
        <button key={`${key}n${i}`} onClick={() => onCite(n)} className="mx-0.5 align-super text-[10px] font-mono font-semibold text-brand hover:underline">[{n}]</button>
      ) : tok);
    }
    last = m.index + tok.length; i++;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

const cells = (l: string) => l.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());

export function Markdown({ text, onCite }: { text: string; onCite?: (n: number) => void }) {
  const lines = (text || "").split(/\r?\n/);
  const blocks: ReactNode[] = [];
  let i = 0, k = 0;
  while (i < lines.length) {
    const l = lines[i];
    if (!l.trim()) { i++; continue; }
    const h = /^(#{1,4})\s+(.*)$/.exec(l);
    if (h) {
      const cls = h[1].length <= 2 ? "text-base" : "text-sm";
      blocks.push(<div key={k++} className={`font-semibold mt-3 mb-1 ${cls}`}>{inline(h[2], onCite, `h${k}`)}</div>);
      i++; continue;
    }
    if (l.trim().startsWith("|") && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1])) {
      const head = cells(l); i += 2; const rows: string[][] = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) { rows.push(cells(lines[i])); i++; }
      blocks.push(
        <div key={k++} className="overflow-x-auto mb-2">
          <table className="tbl"><thead><tr>{head.map((c, j) => <th key={j}>{inline(c, onCite)}</th>)}</tr></thead>
            <tbody>{rows.map((r, a) => <tr key={a}>{r.map((c, j) => <td key={j} className="font-mono">{inline(c, onCite, `t${a}${j}`)}</td>)}</tr>)}</tbody></table>
        </div>);
      continue;
    }
    const ul = /^\s*[-*]\s+/.test(l), ol = /^\s*\d+\.\s+/.test(l);
    if (ul || ol) {
      const items: string[] = [];
      while (i < lines.length && (ul ? /^\s*[-*]\s+/ : /^\s*\d+\.\s+/).test(lines[i])) { items.push(lines[i].replace(ul ? /^\s*[-*]\s+/ : /^\s*\d+\.\s+/, "")); i++; }
      const lis = items.map((it, j) => <li key={j}>{inline(it, onCite, `l${j}`)}</li>);
      blocks.push(ul ? <ul key={k++} className="list-disc pl-5 mb-2">{lis}</ul> : <ol key={k++} className="list-decimal pl-5 mb-2">{lis}</ol>);
      continue;
    }
    const para: string[] = [];
    while (i < lines.length && lines[i].trim() && !/^(#{1,4}\s|\s*[-*]\s|\s*\d+\.\s|\s*\|)/.test(lines[i])) { para.push(lines[i]); i++; }
    if (!para.length) { para.push(l); i++; }
    blocks.push(<p key={k++} className="mb-2">{para.map((p, j) => <Fragment key={j}>{j > 0 && <br />}{inline(p, onCite, `p${j}`)}</Fragment>)}</p>);
  }
  return <div className="text-sm leading-relaxed">{blocks}</div>;
}
