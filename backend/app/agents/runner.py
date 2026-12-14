"""Agent entrypoints (contract §6): run_turn, stream_turn, resume_hitl."""
from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from langgraph.types import Command

from backend.app.agents.graph import get_graph
from backend.app.agents.nodes import NODE_LABELS
from backend.app.db import sqlite as db
from backend.app.observability import langfuse_client as lf
from backend.app.security.auth import UserContext
from backend.app.security.guardrails import scrub_for_egress
from backend.app.security.rls import NotFoundAntiOracle

log = logging.getLogger("covenantiq.runner")
DEFAULT_AB = {"model_alias": "primary", "prompt_version": "v2_grounded_strict", "retrieval_mode": "hybrid_rerank"}


def _ab(ab_config: dict | None) -> dict:
    ab = dict(DEFAULT_AB)
    for k, v in (ab_config or {}).items():
        if k in ab and v:
            ab[k] = v
    return ab


def _token_chunks(text: str, size: int = 24) -> list[str]:
    parts = re.findall(r"\S+\s*|\s+", text or "")
    out, buf = [], ""
    for p in parts:
        buf += p
        if len(buf) >= size:
            out.append(buf)
            buf = ""
    if buf:
        out.append(buf)
    return out


def _public_citation(c: dict) -> dict:
    return {k: c.get(k) for k in ("n", "doc_id", "section_path", "page_num", "snippet", "score", "desk_code", "chunk_id")}


async def stream_turn(query: str, user: UserContext, thread_id: str | None = None,
                      ab_config: dict | None = None) -> AsyncIterator[tuple[str, dict]]:
    t0 = time.perf_counter()
    thread_id = thread_id or f"thr-{uuid.uuid4().hex[:12]}"
    trace_id = lf.new_trace_id()
    ab = _ab(ab_config)
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 30}
    inp = {"thread_id": thread_id, "trace_id": trace_id, "user_query": query, "user_context": user.model_dump(),
           "ab_config": ab}
    step, trajectory, citations = 0, [], []
    cost, model, cache_hit, interrupt_payload = 0.0, None, False, None
    try:
        with lf.trace("covenantiq.chat_turn", trace_id=trace_id, user_id=user.user_id, session_id=thread_id,
                      input={"query": scrub_for_egress(query), "ab_config": ab}) as root:
            graph = await get_graph()
            step += 1
            yield "trajectory", {"step": step, "node": "guard_and_router", "label": NODE_LABELS["guard_and_router"],
                                 "status": "running", "detail": "Authenticating persona, scanning for injection, "
                                                                "resolving borrowers", "ms": 0}
            async for chunk in graph.astream(inp, config, stream_mode="updates"):
                for node, upd in (chunk or {}).items():
                    if node == "__interrupt__":
                        itr = upd[0] if isinstance(upd, (list, tuple)) and upd else upd
                        interrupt_payload = getattr(itr, "value", itr)
                        continue
                    upd = upd or {}
                    for t in upd.get("trajectory") or []:
                        step += 1
                        ev = {"step": step, **{k: v for k, v in t.items() if k != "llm"}}
                        if t.get("llm"):
                            cost += float(t["llm"].get("cost_usd") or 0)
                            model = t["llm"].get("model")
                            cache_hit = bool(t["llm"].get("cache_hit"))
                            ev["llm"] = t["llm"]
                        trajectory.append(ev)
                        yield "trajectory", ev
                    if node == "synthesizer_node" and upd.get("citations") is not None:
                        citations = [_public_citation(c) for c in upd["citations"]]
                        yield "citations", citations
            snap = await graph.aget_state(config)
            vals = dict(snap.values or {})
            if interrupt_payload is None:
                for task in snap.tasks or []:
                    for itr in getattr(task, "interrupts", ()) or ():
                        interrupt_payload = itr.value
            intent = vals.get("intent", "")
            blocked = intent == "BLOCKED"
            final = vals.get("final_answer") or vals.get("draft_answer") or ""
            if interrupt_payload:
                final += (f"\n\n> **Pending Credit Committee approval** - waiver/escalation memo "
                          f"`{interrupt_payload.get('approval_id')}` has been routed to a CREDIT_COMMITTEE_APPROVER. "
                          "No waiver is effective until a human approves it.")
                step += 1
                ev = {"step": step, "node": "hitl_escalation_node", "label": NODE_LABELS["hitl_escalation_node"],
                      "status": "running", "detail": "Interrupted - awaiting Credit Committee decision", "ms": 0}
                trajectory.append(ev)
                yield "trajectory", ev
            for piece in _token_chunks(final):
                yield "token", {"text": piece}
            if interrupt_payload:
                yield "hitl_required", dict(interrupt_payload)
            latency = round((time.perf_counter() - t0) * 1000, 1)
            db.audit(user, "chat.turn", intent, {"thread_id": thread_id, "verdict": vals.get("grounding_verdict"),
                                                 "blocked": blocked, "latency_ms": latency,
                                                 "hitl": (interrupt_payload or {}).get("approval_id")}, trace_id)
            try:  # record the final answer on the root span so the trace shows its output
                root.update(output={"answer": final, "intent": intent, "blocked": blocked,
                                    "verdict": vals.get("grounding_verdict")})
            except Exception:  # noqa: BLE001,S110
                pass
            yield "done", {
                "thread_id": thread_id, "trace_id": trace_id, "langfuse_url": lf.trace_url(trace_id),
                "latency_ms": latency, "cost_usd": round(cost, 6), "cache_hit": cache_hit, "model": model,
                "verdict": vals.get("grounding_verdict") or ("BLOCKED" if blocked else ""), "intent": intent,
                "final_answer": final, "math_results": vals.get("math_results") or {}, "blocked": blocked,
                "hitl": dict(interrupt_payload) if interrupt_payload else None,
                "retrieved_chunk_ids": [c.get("chunk_id") for c in vals.get("retrieved_chunks") or []],
                "citations": citations, "trajectory": trajectory}
    except Exception as e:
        log.exception("chat turn failed")
        yield "error", {"detail": f"{type(e).__name__}: {str(e)[:300]}", "thread_id": thread_id, "trace_id": trace_id}
    finally:
        lf.flush()


async def run_turn(query: str, user: UserContext, thread_id: str | None = None,
                   ab_config: dict | None = None) -> dict:
    result: dict[str, Any] = {}
    async for ev, payload in stream_turn(query, user, thread_id, ab_config):
        if ev == "done":
            result = payload
        elif ev == "error":
            raise RuntimeError(payload["detail"])
    return result


async def resume_hitl(approval_id: str, decision: str, approver: UserContext, comment: str = "") -> dict:
    row = db.get_hitl(approval_id)
    if row is None:
        raise NotFoundAntiOracle()
    if not approver.can_approve_hitl:
        db.audit(approver, "hitl.decide.DENIED", approval_id, {"reason": "role_not_permitted"})
        raise PermissionError("Only CREDIT_COMMITTEE_APPROVER may decide HITL approvals.")
    decision = str(decision).upper()
    if decision not in ("APPROVED", "REJECTED"):
        raise ValueError("decision must be APPROVED or REJECTED")
    if approver.user_id == row.get("requested_by"):
        db.audit(approver, "hitl.decide.DENIED", approval_id, {"reason": "self_approval"})
        raise PermissionError("Four-eyes principle: you cannot approve or reject your own request.")
    # Claim first (atomic UPDATE ... WHERE status='PENDING'), then resume: a second/concurrent decide gets 409.
    if not db.update_hitl(approval_id, decision, approver.user_id, comment):
        raise ValueError(f"Approval {approval_id} has already been decided.")
    config = {"configurable": {"thread_id": row["thread_id"]}, "recursion_limit": 30}
    graph = await get_graph()
    final = None
    try:
        snap = await graph.aget_state(config)
        if snap.next:
            out = await graph.ainvoke(Command(resume={"decision": decision, "approver_name": approver.name,
                                                      "approver_id": approver.user_id, "comment": comment}), config)
            final = (out or {}).get("final_answer")
    except Exception as e:
        log.warning("graph resume failed for %s: %s", approval_id, e)
    if not final:  # no paused graph (e.g. memo drafted via MCP/REST tool) -> decision recorded on the memo itself
        final = (row.get("memo_markdown") or "") + (f"\n\n---\n**{decision} by {approver.name}** (Credit Committee) - "
                                                    f"approval {approval_id}." + (f" Comment: {comment}" if comment else ""))
    audit_id = db.audit(approver, f"hitl.{decision.lower()}", approval_id,
                        {"borrower_id": row.get("borrower_id"), "thread_id": row["thread_id"], "comment": comment})
    return {"status": decision, "final_answer": final, "audit_id": audit_id, "approval_id": approval_id,
            "thread_id": row["thread_id"], "decided_by": approver.name}
