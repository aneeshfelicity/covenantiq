"""Regex PII scrubber applied at Silver (and re-checked by the output verifier)."""
from __future__ import annotations

import re

_SSN = re.compile(r"(?<![\d-])\d{3}-\d{2}-\d{4}(?![\d-])")
_TIN = re.compile(r"(?<![\d-])\d{2}-\d{7}(?![\d-])")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<![\w-])(?:\+1[-.\s])?\(?\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}(?![\d-])")
_ACCT = re.compile(r"\bACCT-[\dA-Z-]{6,}\b|\b(?:account|acct)\s*(?:no\.?|number|#)?\s*:?\s*\d{8,17}\b", re.IGNORECASE)

PII_PATTERNS = {"ssn": _SSN, "tin": _TIN, "email": _EMAIL, "phone": _PHONE, "account": _ACCT}


def mask_tin(tin: str) -> str:
    digits = re.sub(r"\D", "", tin or "")
    return f"***-**-{digits[-4:]}" if digits else ""


def scrub(text: str) -> tuple[str, int]:
    """Return (scrubbed_text, number_of_redactions)."""
    count = 0

    def sub(pattern, repl_fn):
        nonlocal text, count
        text, n = pattern.subn(repl_fn, text)
        count += n

    sub(_SSN, "[REDACTED_SSN]")
    sub(_ACCT, "[REDACTED_ACCT]")
    sub(_TIN, lambda m: mask_tin(m.group(0)))
    sub(_EMAIL, "[REDACTED_EMAIL]")
    sub(_PHONE, "[REDACTED_PHONE]")
    return text, count


def contains_pii(text: str) -> bool:
    """True if raw (unmasked) PII patterns remain. Masked TINs (***-**-1234) do not match."""
    return any(p.search(text) for p in PII_PATTERNS.values())
