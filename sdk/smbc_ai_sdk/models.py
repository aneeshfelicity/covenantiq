from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class _M(BaseModel):
    model_config = ConfigDict(extra="allow")


class Persona(_M):
    persona_id: str
    name: str
    role: str
    allowed_desks: list[str] = []
    can_approve_hitl: bool = False
    title: str | None = None


class Citation(_M):
    n: int | None = None
    doc_id: str | None = None
    section_path: str | None = None
    page_num: int | None = None
    snippet: str | None = None
    score: float | None = None
    desk_code: str | None = None


class ChatResponse(_M):
    thread_id: str | None = None
    trace_id: str | None = None
    intent: str | None = None
    final_answer: str = ""
    citations: list[dict[str, Any]] = []
    math_results: dict[str, Any] | list[Any] | None = None
    verdict: Any = None
    hitl: dict[str, Any] | None = None
    blocked: bool = False
    latency_ms: float | None = None
    cost_usd: float | None = None
    model: str | None = None


class CovenantStatus(_M):
    borrower_id: str | None = None


class StressResult(_M):
    borrower_id: str | None = None


class HitlDecision(_M):
    status: str | None = None
    final_answer: str | None = None
    audit_id: str | None = None
