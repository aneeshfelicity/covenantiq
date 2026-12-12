"""StateGraph assembly + checkpointer (AsyncSqliteSaver at data/checkpoints.db; MemorySaver fallback).
The graph is compiled once per event loop (aiosqlite connections are loop-bound)."""
from __future__ import annotations

import asyncio
import logging

from langgraph.graph import END, START, StateGraph

from backend.app.agents import nodes
from backend.app.agents.state import CovenantIQState
from backend.app.config import settings

log = logging.getLogger("covenantiq.graph")
_compiled: dict[int, object] = {}
_savers: dict[int, object] = {}
checkpointer_kind = "none"


def route_after_guard(state: CovenantIQState) -> str:
    intent = state.get("intent")
    if intent == "BLOCKED":
        return END
    return "policy_rag_agent" if intent == "POLICY_QA" else "credit_and_sql_agent"


def route_after_verifier(state: CovenantIQState) -> str:
    if state.get("grounding_verdict") == "PASS":
        return "hitl_escalation_node" if state.get("needs_hitl") else END
    if not state.get("final_answer") and int(state.get("retry_count") or 0) <= nodes.MAX_RETRIES:
        return "synthesizer_node"
    return END


def build_graph() -> StateGraph:
    g = StateGraph(CovenantIQState)
    g.add_node("guard_and_router", nodes.guard_and_router)
    g.add_node("policy_rag_agent", nodes.policy_rag_agent)
    g.add_node("credit_and_sql_agent", nodes.credit_and_sql_agent)
    g.add_node("synthesizer_node", nodes.synthesizer_node)
    g.add_node("verifier_node", nodes.verifier_node)
    g.add_node("hitl_escalation_node", nodes.hitl_escalation_node)
    g.add_edge(START, "guard_and_router")
    g.add_conditional_edges("guard_and_router", route_after_guard,
                            ["policy_rag_agent", "credit_and_sql_agent", END])
    g.add_edge("policy_rag_agent", "synthesizer_node")
    g.add_edge("credit_and_sql_agent", "synthesizer_node")
    g.add_edge("synthesizer_node", "verifier_node")
    g.add_conditional_edges("verifier_node", route_after_verifier, ["synthesizer_node", "hitl_escalation_node", END])
    g.add_edge("hitl_escalation_node", END)
    return g


async def _make_saver():
    global checkpointer_kind
    try:
        import aiosqlite
        from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

        settings.checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        pending = aiosqlite.connect(str(settings.checkpoint_path), timeout=30)
        try:  # daemon worker thread: never block interpreter exit (evals call run_turn via asyncio.run)
            pending._thread.daemon = True
        except Exception:
            pass
        conn = await pending
        await conn.execute("PRAGMA journal_mode=WAL")
        saver = AsyncSqliteSaver(conn)
        await saver.setup()
        checkpointer_kind = "AsyncSqliteSaver"
        return saver
    except Exception as e:  # pragma: no cover
        from langgraph.checkpoint.memory import MemorySaver

        log.warning("AsyncSqliteSaver unavailable (%s); using MemorySaver", e)
        checkpointer_kind = "MemorySaver"
        return MemorySaver()


async def get_graph():
    loop = asyncio.get_running_loop()
    key = id(loop)
    hit = _compiled.get(key)
    if hit is None or hit[0] is not loop:
        for k in [k for k, v in _compiled.items() if v[0].is_closed()]:  # drop graphs of dead loops
            _compiled.pop(k, None)
            _savers.pop(k, None)
        saver = await _make_saver()
        hit = (loop, build_graph().compile(checkpointer=saver))
        _compiled[key], _savers[key] = hit, saver
    return hit[1]


async def close_graph() -> None:
    """Close the checkpointer connection bound to the current loop (FastAPI lifespan shutdown)."""
    key = id(asyncio.get_running_loop())
    saver = _savers.pop(key, None)
    _compiled.pop(key, None)
    conn = getattr(saver, "conn", None)
    if conn is not None:
        try:
            await conn.close()
        except Exception:
            pass
