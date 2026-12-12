from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


class CovenantIQState(TypedDict, total=False):
    thread_id: str
    trace_id: str
    user_query: str
    user_context: dict
    ab_config: dict
    intent: str
    target_borrower_ids: list[str]
    needs_hitl: bool
    retry_count: int
    retrieved_chunks: list[dict]
    sql_results: list[dict]
    math_results: dict
    draft_answer: str
    citations: list[dict]
    hitl_payload: dict | None
    hitl_decision: dict | None
    grounding_verdict: str
    grounding_feedback: str
    final_answer: str
    trajectory: Annotated[list[dict[str, Any]], operator.add]
