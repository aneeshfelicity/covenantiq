"""No-op-safe Langfuse wrapper. Uses Langfuse SDK v3 (OTel-based) when keys are present; otherwise silently no-ops."""
from __future__ import annotations

import contextlib
import logging
import uuid
from collections.abc import Iterator
from typing import Any

from backend.app.config import settings

log = logging.getLogger("covenantiq.langfuse")
_client: Any = None
_init_done = False


def enabled() -> bool:
    return bool(settings.langfuse_public_key and settings.langfuse_secret_key)


def init() -> Any:
    global _client, _init_done
    if _init_done:
        return _client
    _init_done = True
    if not enabled():
        return None
    try:
        from langfuse import Langfuse

        _client = Langfuse(public_key=settings.langfuse_public_key, secret_key=settings.langfuse_secret_key,
                           host=settings.langfuse_host)
    except Exception as e:  # pragma: no cover
        log.warning("Langfuse disabled: %s", e)
        _client = None
    return _client


def new_trace_id() -> str:
    c = init()
    if c is not None:
        try:
            return c.create_trace_id()
        except Exception:
            pass
    return uuid.uuid4().hex  # 32 hex chars, W3C-compatible


def trace_url(trace_id: str | None) -> str | None:
    if not trace_id or not enabled():
        return None
    c = init()
    try:
        if c is not None and hasattr(c, "get_trace_url"):
            return c.get_trace_url(trace_id=trace_id)
    except Exception:
        pass
    return f"{settings.langfuse_host.rstrip('/')}/trace/{trace_id}"


class _NoopSpan:
    def update(self, **_: Any) -> None: ...
    def update_trace(self, **_: Any) -> None: ...
    def end(self, **_: Any) -> None: ...


@contextlib.contextmanager
def span(name: str, trace_id: str | None = None, as_type: str = "span", input: Any = None,
         metadata: dict | None = None, **kw: Any) -> Iterator[Any]:
    """Context manager yielding a span-like object (real Langfuse observation or no-op). Never raises on telemetry."""
    c = init()
    cm = None
    obj: Any = _NoopSpan()
    if c is not None:
        try:
            tc = {"trace_id": trace_id} if trace_id else None
            cm = c.start_as_current_observation(name=name, as_type=as_type, input=input, metadata=metadata,
                                                trace_context=tc, **kw)
            obj = cm.__enter__()
        except Exception as e:  # pragma: no cover
            log.debug("langfuse span failed: %s", e)
            cm, obj = None, _NoopSpan()
    try:
        yield obj
    finally:
        if cm is not None:
            try:
                cm.__exit__(None, None, None)
            except Exception:
                pass


@contextlib.contextmanager
def trace(name: str, trace_id: str | None = None, user_id: str | None = None, session_id: str | None = None,
          input: Any = None, metadata: dict | None = None) -> Iterator[Any]:
    """Root span whose trace name, user and session propagate to every child span.

    Langfuse SDK v5 removed span.update_trace(); trace-level attributes are set with propagate_attributes(),
    which must wrap span creation so the root and all children carry them.
    """
    attrs: Any = contextlib.nullcontext()
    if init() is not None:
        try:
            from langfuse import propagate_attributes

            attrs = propagate_attributes(trace_name=name, user_id=user_id, session_id=session_id)
        except Exception as e:  # pragma: no cover
            log.debug("langfuse propagate_attributes failed: %s", e)
    with attrs, span(name, trace_id=trace_id, input=input, metadata=metadata) as s:
        yield s


def generation(name: str, trace_id: str | None, model: str, input: Any = None, **kw: Any):
    return span(name, trace_id=trace_id, as_type="generation", input=input, model=model, **kw)


def flush() -> None:
    try:
        if _client is not None:
            _client.flush()
    except Exception:
        pass
