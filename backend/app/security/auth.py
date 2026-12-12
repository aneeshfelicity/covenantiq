"""Synthetic Entra-ID-style personas + HS256 JWT auth (contract §4)."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from backend.app.config import settings

ALL_DESKS = ["ENERGY_INFRA", "TRANSPORT_SUPPLY", "HEALTHCARE_LIFE_SCI", "TECH_SEMICONDUCTORS"]
ALGO = "HS256"
TOKEN_TTL_S = 12 * 3600


@dataclass(frozen=True)
class Persona:
    user_id: str
    name: str
    role: str
    allowed_desks: list[str] = field(default_factory=list)
    can_approve_hitl: bool = False
    title: str = ""
    persona_id: str = ""


PERSONAS: dict[str, Persona] = {
    "maya": Persona("u-maya-lin", "Maya Lin", "ANALYST_ENERGY", ["ENERGY_INFRA"], False,
                    "Credit Analyst, Energy & Infrastructure Desk", "maya"),
    "david": Persona("u-david-park", "David Park", "ANALYST_HEALTHCARE", ["HEALTHCARE_LIFE_SCI"], False,
                     "Credit Analyst, Healthcare & Life Sciences Desk", "david"),
    "elena": Persona("u-elena-rostova", "Elena Rostova", "COMPLIANCE_2LOD", list(ALL_DESKS), False,
                     "Second Line of Defense - Credit Risk Compliance", "elena"),
    "kenji": Persona("u-kenji-takahashi", "Kenji Takahashi", "CREDIT_COMMITTEE_APPROVER", list(ALL_DESKS), True,
                     "Managing Director, Credit Committee", "kenji"),
}


class UserContext(BaseModel):
    user_id: str
    name: str
    role: str
    allowed_desks: list[str]
    can_approve_hitl: bool = False
    persona_id: str = ""


def persona_public(pid: str) -> dict:
    p = PERSONAS[pid]
    return {"persona_id": pid, "name": p.name, "role": p.role, "allowed_desks": list(p.allowed_desks),
            "can_approve_hitl": p.can_approve_hitl, "title": p.title}


def user_for_persona(pid: str) -> UserContext:
    p = PERSONAS[pid]
    return UserContext(user_id=p.user_id, name=p.name, role=p.role, allowed_desks=list(p.allowed_desks),
                       can_approve_hitl=p.can_approve_hitl, persona_id=pid)


def _secret() -> str:
    return getattr(settings, "jwt_secret", None) or "dev-only-change-me-covenantiq-hs256-secret"


def issue_token(pid: str, ttl_s: int = TOKEN_TTL_S) -> str:
    if pid not in PERSONAS:
        raise KeyError(pid)
    p = PERSONAS[pid]
    claims = {"sub": p.user_id, "oid": p.user_id, "name": p.name, "roles": [p.role],
              "allowed_desks": list(p.allowed_desks), "can_approve_hitl": p.can_approve_hitl, "persona_id": pid,
              "iat": int(time.time()), "exp": int(time.time()) + ttl_s}
    return jwt.encode(claims, _secret(), algorithm=ALGO)


def decode_token(token: str) -> UserContext:
    claims = jwt.decode(token, _secret(), algorithms=[ALGO])
    roles = claims.get("roles") or []
    desks = [d for d in (claims.get("allowed_desks") or []) if d in ALL_DESKS]
    return UserContext(user_id=claims["sub"], name=claims.get("name", ""), role=roles[0] if roles else "NONE",
                       allowed_desks=desks, can_approve_hitl=bool(claims.get("can_approve_hitl")),
                       persona_id=claims.get("persona_id", ""))


_bearer = HTTPBearer(auto_error=False)


def get_current_user(creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> UserContext:
    """Missing/invalid token => no access (401). Default-deny."""
    if creds is None or not creds.credentials:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing bearer token.",
                            headers={"WWW-Authenticate": "Bearer"})
    try:
        return decode_token(creds.credentials)
    except Exception:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token.",
                            headers={"WWW-Authenticate": "Bearer"})
