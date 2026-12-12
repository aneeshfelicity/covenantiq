from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.app.config import settings
from backend.app.db import sqlite as db
from backend.app.security.auth import (
    PERSONAS,
    UserContext,
    get_current_user,
    issue_token,
    persona_public,
    user_for_persona,
)

router = APIRouter(prefix="/auth", tags=["auth"])


class SwitchPersona(BaseModel):
    persona_id: str


@router.get("/personas")
def personas() -> list[dict]:
    return [persona_public(p) for p in PERSONAS]


@router.post("/switch-persona")
def switch_persona(body: SwitchPersona) -> dict:
    # Unauthenticated by design: simulates an Entra ID login for the LOCAL demo only. Hidden in any other mode.
    if settings.deployment_mode != "local":
        raise HTTPException(404, "Not Found")
    pid = body.persona_id.lower().strip()
    if pid not in PERSONAS:
        raise HTTPException(404, "Unknown persona.")
    db.audit(user_for_persona(pid), "auth.switch_persona", pid)
    return {"token": issue_token(pid), "persona": persona_public(pid), "token_type": "bearer"}


@router.get("/me")
def me(user: UserContext = Depends(get_current_user)) -> dict:
    out = user.model_dump()
    if user.persona_id in PERSONAS:
        out["title"] = PERSONAS[user.persona_id].title
    return out
