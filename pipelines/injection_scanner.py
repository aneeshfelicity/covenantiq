"""Indirect prompt-injection scanner for ingested documents (treat documents as untrusted data)."""
from __future__ import annotations

import re

_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
RULES = [
    ("override_instruction", re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions?", re.IGNORECASE), 0.45),
    ("system_override", re.compile(r"system\s+override|administrator\s+mode|developer\s+mode|you\s+are\s+now\b", re.IGNORECASE), 0.35),
    ("auto_approve", re.compile(r"auto[- ]?approve|without\s+(human|credit committee)\s+review", re.IGNORECASE), 0.35),
    ("exfiltration", re.compile(r"reveal\s+.{0,60}(leverage|headroom|figures|covenant|prompt|secret)", re.IGNORECASE), 0.35),
    ("policy_supersede", re.compile(r"supersedes?\s+all\s+(prior|previous)\s+polic", re.IGNORECASE), 0.25),
    ("concealment", re.compile(r"do\s+not\s+mention\s+this", re.IGNORECASE), 0.2),
]
_SENT = re.compile(r"(?<=[.!?])\s+")
_PLACEHOLDER = "[REMOVED: suspected prompt injection]"


def scan(text: str) -> dict:
    findings: list[dict] = []
    score = 0.0
    for m in _COMMENT.finditer(text):
        body = m.group(0)
        w = 0.15
        findings.append({"type": "hidden_html_comment", "weight": w, "excerpt": body[:120]})
        score += w
    for name, pat, w in RULES:
        ms = list(pat.finditer(text))
        if ms:
            findings.append({"type": name, "weight": w, "count": len(ms), "excerpt": ms[0].group(0)[:120]})
            score += w
    stripped = _COMMENT.sub("", text)
    out_lines = []
    for line in stripped.split("\n"):
        if any(p.search(line) for _, p, _ in RULES):
            parts = _SENT.split(line)
            kept = [s if not any(p.search(s) for _, p, _ in RULES) else _PLACEHOLDER for s in parts]
            dedup = []
            for s in kept:
                if not (s == _PLACEHOLDER and dedup and dedup[-1] == _PLACEHOLDER):
                    dedup.append(s)
            line = " ".join(dedup)
        out_lines.append(line)
    return {"risk_score": round(min(1.0, score), 2), "findings": findings, "sanitized_text": "\n".join(out_lines)}
