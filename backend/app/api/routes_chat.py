from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from backend.app.agents.runner import resume_hitl, run_turn, stream_turn
from backend.app.db import sqlite as db
from backend.app.security.auth import UserContext, get_current_user
from backend.app.security.rate_limit import rate_limited_user
from backend.app.security.rls import ANTI_ORACLE_HTTP, NotFoundAntiOracle

router = APIRouter(tags=["chat"])


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    thread_id: str | None = None
    ab_config: dict | None = None


class Decision(BaseModel):
    decision: str
    comment: str = ""


def _thread_for(user: UserContext, thread_id: str | None) -> str | None:
    """Namespace client-supplied thread ids per user so nobody can write into another user's checkpoint."""
    if thread_id and not thread_id.startswith(f"{user.user_id}:"):
        return f"{user.user_id}:{thread_id}"
    return thread_id


@router.post("/chat")
async def chat(body: ChatRequest, user: UserContext = Depends(rate_limited_user)):
    thread_id = _thread_for(user, body.thread_id)

    async def gen():
        async for event, payload in stream_turn(body.message, user, thread_id, body.ab_config):
            yield {"event": event, "data": json.dumps(payload, default=str)}

    return EventSourceResponse(gen(), ping=15)


@router.post("/chat/sync")
async def chat_sync(body: ChatRequest, user: UserContext = Depends(rate_limited_user)) -> dict:
    try:
        return await run_turn(body.message, user, _thread_for(user, body.thread_id), body.ab_config)
    except RuntimeError as e:
        raise HTTPException(500, str(e))


@router.get("/hitl/pending")
def hitl_pending(user: UserContext = Depends(get_current_user), include_decided: bool = False) -> list[dict]:
    status = None if include_decided else "PENDING"
    if user.role in ("COMPLIANCE_2LOD", "CREDIT_COMMITTEE_APPROVER"):
        return db.list_hitl(status=status)
    return db.list_hitl(status=status, requested_by=user.user_id)


@router.post("/hitl/{approval_id}/decide")
async def hitl_decide(approval_id: str, body: Decision, user: UserContext = Depends(get_current_user)) -> dict:
    if not user.can_approve_hitl:
        db.audit(user, "hitl.decide.DENIED", approval_id, {"reason": "role_not_permitted"})
        raise HTTPException(403, "Only CREDIT_COMMITTEE_APPROVER may approve or reject.")
    if body.decision.upper() not in ("APPROVED", "REJECTED"):
        raise HTTPException(422, "decision must be APPROVED or REJECTED")
    try:
        return await resume_hitl(approval_id, body.decision, user, body.comment)
    except NotFoundAntiOracle:
        raise HTTPException(404, ANTI_ORACLE_HTTP)
    except PermissionError as e:  # role or four-eyes (self-approval)
        raise HTTPException(403, str(e))
    except ValueError as e:  # already decided / lost the race
        raise HTTPException(409, str(e))
