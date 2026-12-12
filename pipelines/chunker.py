"""Heading-hierarchical Markdown chunker with atomic tables and breadcrumb section paths."""
from __future__ import annotations

import re

MAX_TABLE_TOKENS = 900
PROSE_TOKENS = 450
OVERLAP = 60
_H = re.compile(r"^(#{1,4})\s+(.*\S)\s*$")


def est_tokens(text: str) -> int:
    return int(len(text.split()) * 1.3) + 1


def _label(level: int, title: str) -> str:
    m = re.match(r"(ARTICLE\s+[IVXLC]+)\b", title)
    return m.group(1) if m else title


def _split_prose(text: str) -> list[str]:
    words = text.split()
    win = int(PROSE_TOKENS / 1.3)
    ov = int(OVERLAP / 1.3)
    if len(words) <= win:
        return [text]
    out, i = [], 0
    while i < len(words):
        out.append(" ".join(words[i:i + win]))
        if i + win >= len(words):
            break
        i += win - ov
    return out


def _split_table(lines: list[str]) -> list[list[str]]:
    if est_tokens("\n".join(lines)) <= MAX_TABLE_TOKENS or len(lines) < 5:
        return [lines]
    head, rows = lines[:2], lines[2:]
    parts, cur = [], []
    for r in rows:
        if cur and est_tokens("\n".join(head + cur + [r])) > MAX_TABLE_TOKENS:
            parts.append(head + cur)
            cur = []
        cur.append(r)
    if cur:
        parts.append(head + cur)
    return parts


def chunk_markdown(text: str, doc_id: str) -> list[dict]:
    stack: list[tuple[int, str, str]] = []  # (level, label, full heading line)
    raw: list[tuple[str, str, bool]] = []  # (section_path, text, is_table)
    prose: list[str] = []
    table: list[str] = []

    def path() -> str:
        return " > ".join(s[1] for s in stack)

    def header() -> str:
        return stack[-1][2] if stack else ""

    def flush_prose():
        body = "\n".join(prose).strip()
        prose.clear()
        if not body:
            return
        for piece in _split_prose(body):
            raw.append((path(), (header() + "\n" + piece).strip(), False))

    def flush_table():
        if not table:
            return
        for part in _split_table(table):
            raw.append((path(), (header() + "\n" + "\n".join(part)).strip(), True))
        table.clear()

    for line in text.split("\n"):
        m = _H.match(line)
        if m:
            flush_table()
            flush_prose()
            level, title = len(m.group(1)), m.group(2)
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, _label(level, title), title))
            continue
        if line.lstrip().startswith("|"):
            flush_prose()
            table.append(line.strip())
        else:
            flush_table()
            prose.append(line)
    flush_table()
    flush_prose()

    chunks = []
    for i, (sp, t, is_tbl) in enumerate(raw):
        chunks.append({
            "chunk_id": f"{doc_id}::{i:03d}", "doc_id": doc_id, "chunk_index": i,
            "section_path": sp, "page_num": i // 4 + 1, "text": t,
            "token_count": est_tokens(t), "contains_table": is_tbl,
        })
    return chunks
