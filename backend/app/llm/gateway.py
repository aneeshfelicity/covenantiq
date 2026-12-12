"""LLM gateway: LiteLLM with primary->secondary->fallback, deterministic mock mode, desk-scoped semantic cache,
FinOps logging of every call to `llm_calls`."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from typing import Any

from backend.app.config import settings
from backend.app.db import sqlite as db
from backend.app.observability import langfuse_client as lf

log = logging.getLogger("covenantiq.llm")

_PRICES = {  # USD per 1M tokens (input, output) - indicative list prices
    "gpt-4o-mini": (0.15, 0.60),
    "claude-3-5-haiku-20241022": (0.80, 4.00),
    "ollama/llama3.1": (0.0, 0.0),
}


def llm_mode() -> str:
    mode = (os.environ.get("LLM_MODE") or settings.llm_mode or "auto").lower()
    if mode == "mock":
        return "mock"
    has_key = bool(os.environ.get("OPENAI_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")
                   or os.environ.get("GEMINI_API_KEY") or settings.has_llm_key)
    return "live" if has_key else "mock"


def model_for(alias: str) -> str:
    return {"primary": settings.model_primary, "secondary": settings.model_secondary,
            "fallback": settings.model_fallback}.get(alias, alias)


def _chain(alias: str) -> list[str]:
    order = ["primary", "secondary", "fallback"]
    start = order.index(alias) if alias in order else 0
    return [model_for(a) for a in order[start:]]


def normalize_query(q: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s§().%-]", " ", (q or "").lower())).strip()


def desk_scope_str(allowed_desks: list[str] | None) -> str:
    return ",".join(sorted(set(allowed_desks or [])))


def cache_key(allowed_desks: list[str], prompt_version: str, model_alias: str, retrieval_mode: str, query: str) -> str:
    raw = json.dumps([sorted(set(allowed_desks or [])), prompt_version, model_alias, retrieval_mode,
                      normalize_query(query)])
    return hashlib.sha256(raw.encode()).hexdigest()


def _cost(model: str, pt: int, ct: int) -> float:
    p = _PRICES.get(model)
    if not p:
        return 0.0
    return round(pt / 1e6 * p[0] + ct / 1e6 * p[1], 8)


def _est_tokens(text: str) -> int:
    return max(1, len(text or "") // 4)


def _fuzzy_lookup(scope: str, query: str) -> dict | None:
    if os.environ.get("COVENANTIQ_FUZZY_CACHE", "0") != "1":
        return None
    try:
        import numpy as np

        from pipelines.embeddings import get_embedder

        emb = get_embedder()
        rows = db.cache_list_scope(scope, 200)
        if not rows:
            return None
        vecs = np.asarray(emb.embed([query] + [r["query"] for r in rows]), dtype="float32")
        sims = vecs[1:] @ vecs[0]
        i = int(sims.argmax())
        return rows[i] if float(sims[i]) >= 0.95 else None
    except Exception:
        return None


async def complete(messages: list[dict], model_alias: str = "primary", user: Any = None, trace: str | None = None,
                   temperature: float = 0, *, cache_query: str | None = None, prompt_version: str = "",
                   retrieval_mode: str = "", use_cache: bool = True, mock_response: str | None = None,
                   max_tokens: int = 4000, name: str = "llm") -> dict:
    """Returns {text, model, prompt_tokens, completion_tokens, cost_usd, latency_ms, cache_hit}."""
    t0 = time.perf_counter()
    desks = list(getattr(user, "allowed_desks", None) or [])
    desk_scope = desk_scope_str(desks)
    key = scope = None
    if use_cache and cache_query:
        key = cache_key(desks, prompt_version, model_alias, retrieval_mode, cache_query)
        scope = f"{desk_scope}|{prompt_version}|{model_alias}|{retrieval_mode}"
        hit = db.cache_get(key) or _fuzzy_lookup(scope, cache_query)
        if hit:
            try:
                payload = json.loads(hit["response"])
            except Exception:
                payload = {"text": hit["response"], "model": model_for(model_alias)}
            lat = round((time.perf_counter() - t0) * 1000, 2)
            out = {"text": payload.get("text", ""), "model": payload.get("model", model_for(model_alias)),
                   "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0, "latency_ms": lat, "cache_hit": True}
            db.log_llm_call(trace or "", out["model"], desk_scope, 0, 0, 0.0, lat, True)
            return out

    prompt_text = "\n".join(str(m.get("content", "")) for m in messages)
    text, model, pt, ct, cost = None, None, 0, 0, 0.0
    if llm_mode() == "live":
        try:
            import litellm

            litellm.suppress_debug_info = True
            litellm.drop_params = True  # newer reasoning models reject some sampling params (e.g. temperature)
            for m in _chain(model_alias):
                try:
                    with lf.generation(name, trace, model=m, input=messages) as gen:
                        kw = {} if re.search(r"claude-(opus|sonnet|haiku|fable)-[5-9]", m) else {"temperature": temperature}
                        resp = await litellm.acompletion(model=m, messages=messages, max_tokens=max_tokens,
                                                         timeout=60, **kw)
                        text = resp.choices[0].message.content or ""
                        usage = getattr(resp, "usage", None)
                        pt = int(getattr(usage, "prompt_tokens", 0) or _est_tokens(prompt_text))
                        ct = int(getattr(usage, "completion_tokens", 0) or _est_tokens(text))
                        try:
                            cost = float(litellm.completion_cost(completion_response=resp))
                        except Exception:
                            cost = _cost(m, pt, ct)
                        gen.update(output=text, usage_details={"input": pt, "output": ct}, cost_details={"total": cost})
                    model = m
                    break
                except Exception as e:
                    log.warning("LLM %s failed (%s); falling back", m, str(e)[:200])
                    text = None
        except Exception as e:  # litellm import failure
            log.warning("litellm unavailable: %s", e)
    if text is None:  # mock mode or all providers failed => deterministic
        text = mock_response if mock_response is not None else _default_mock(messages)
        model = "mock-deterministic"
        pt, ct, cost = _est_tokens(prompt_text), _est_tokens(text), 0.0
        with lf.generation(name, trace, model=model, input={"mode": "mock"}) as gen:
            gen.update(output=text[:2000])
    lat = round((time.perf_counter() - t0) * 1000, 2)
    db.log_llm_call(trace or "", model, desk_scope, pt, ct, cost, lat, False)
    if key and text:
        db.cache_put(key, scope, cache_query, json.dumps({"text": text, "model": model}))
    return {"text": text, "model": model, "prompt_tokens": pt, "completion_tokens": ct, "cost_usd": cost,
            "latency_ms": lat, "cache_hit": False}


def _default_mock(messages: list[dict]) -> str:
    last = next((m.get("content", "") for m in reversed(messages) if m.get("role") == "user"), "")
    return "MOCK: " + hashlib.sha256(str(last).encode()).hexdigest()[:12]
