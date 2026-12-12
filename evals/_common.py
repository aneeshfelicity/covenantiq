"""Shared helpers: user-context construction from persona ids."""
from __future__ import annotations


def user_for_persona(persona_id: str):
    from backend.app.security.auth import user_for_persona as _u

    return _u(persona_id)
