"""Row-level security helpers + anti-oracle semantics (contract §4)."""
from __future__ import annotations

from typing import Any

GLOBAL_POLICY = "GLOBAL_POLICY"
ROW_CAP = 50
ANTI_ORACLE_HTTP = "Resource not found or not accessible."
ANTI_ORACLE_CHAT = "I can't find a borrower matching that request within your entitlements."


class NotFoundAntiOracle(Exception):
    """Raised identically for missing AND unauthorized resources (no existence oracle)."""

    def __init__(self, detail: str = ANTI_ORACLE_HTTP):
        super().__init__(detail)
        self.detail = detail


def _desks(user: Any) -> list[str]:
    d = getattr(user, "allowed_desks", None)
    if d is None and isinstance(user, dict):
        d = user.get("allowed_desks")
    return list(d or [])


def scope_desks(user: Any) -> list[str]:
    return sorted(set(_desks(user))) + [GLOBAL_POLICY]


def desk_allowed(user: Any, desk_code: str | None) -> bool:
    return bool(desk_code) and desk_code in scope_desks(user)


def assert_borrower_access(user: Any, borrower_id: str) -> dict:
    """Returns the borrower master row if accessible, else raises NotFoundAntiOracle (same for missing)."""
    from backend.app.tools.lakehouse_sql import borrower_master  # lazy (avoid cycles)

    row = borrower_master().get(str(borrower_id or "").upper().strip())
    if row is None or row.get("desk_code") not in _desks(user):
        raise NotFoundAntiOracle()
    return row


def cap_rows(rows: list, limit: int | None = None) -> list:
    n = min(int(limit or ROW_CAP), ROW_CAP)
    return rows[: max(n, 0)]
