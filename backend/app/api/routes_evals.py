from __future__ import annotations

import asyncio
import inspect
import json

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel

from backend.app.config import settings
from backend.app.db import sqlite as db
from backend.app.security.auth import UserContext, get_current_user

router = APIRouter(tags=["evals"])
OVERSIGHT_ROLES = ("COMPLIANCE_2LOD", "CREDIT_COMMITTEE_APPROVER")


def _require_oversight(user: UserContext) -> None:
    if user.role not in OVERSIGHT_ROLES:
        raise HTTPException(403, "Running evals is restricted to 2LOD Compliance and Credit Committee.")


def _own_items(user: UserContext, items: list) -> list:
    """Analysts see aggregate metrics, but only eval items asked as their own persona (items hold cross-desk Q&A)."""
    if user.role in OVERSIGHT_ROLES:
        return items
    return [i for i in items or [] if isinstance(i, dict) and i.get("persona_id") == user.persona_id]


class EvalRunBody(BaseModel):
    suite: str = "all"
    ab_config: dict | None = None


class ABBody(BaseModel):
    experiment: str = "retrieval"


def _call(fn, *args, **kw):
    res = fn(*args, **kw)
    if inspect.isawaitable(res):
        res = asyncio.run(res)
    return res


def _eval_job(job_id: str, suite: str, ab_config: dict | None) -> None:
    try:
        db.update_job(job_id, status="running", progress=5, detail={"message": f"running {suite} suite"})
        from evals.runner import run_suite  # owned by evals module (lazy import)

        result = _call(run_suite, suite, ab_config)
        summary = result.get("metrics") if isinstance(result, dict) else None
        db.update_job(job_id, status="done", progress=100,
                      detail={"message": "complete", "run_id": (result or {}).get("run_id") if isinstance(result, dict) else None,
                              "metrics": summary})
    except Exception as e:
        db.update_job(job_id, status="failed", detail={"message": f"{type(e).__name__}: {str(e)[:300]}"})


@router.post("/evals/run", status_code=202)
def evals_run(body: EvalRunBody, background: BackgroundTasks, user: UserContext = Depends(get_current_user)) -> dict:
    if body.suite not in ("golden", "redteam", "all"):
        raise HTTPException(422, "suite must be golden|redteam|all")
    _require_oversight(user)
    job_id = db.insert_job("eval_run", {"suite": body.suite, "ab_config": body.ab_config, "requested_by": user.user_id})
    db.audit(user, "evals.run", body.suite, {"job_id": job_id})
    background.add_task(_eval_job, job_id, body.suite, body.ab_config)
    return {"job_id": job_id, "status": "queued"}


def _shape_eval(row: dict) -> dict:
    metrics = row.get("metrics_json") or row.get("metrics") or {}
    items = row.get("items_json") or row.get("items") or []
    gate = metrics.get("gate") if isinstance(metrics, dict) else None
    return {"run_id": row.get("run_id"), "ts": row.get("ts"), "suite": row.get("suite"),
            "config": row.get("config_json") or row.get("config"),
            "metrics": {k: v for k, v in metrics.items() if k != "gate"} if isinstance(metrics, dict) else metrics,
            "items": items, "gate": row.get("gate") or gate or {"passed": None, "failures": []}}


@router.get("/evals/latest")
def evals_latest(user: UserContext = Depends(get_current_user)) -> dict:
    out = _latest_eval()
    return {**out, "items": _own_items(user, out.get("items") or [])}


def _latest_eval() -> dict:
    p = settings.data_dir / "eval_latest.json"
    row = db.latest_eval_run()
    if p.exists():
        try:
            file_data = json.loads(p.read_text(encoding="utf-8"))
            if not row or str(file_data.get("ts", "")) >= str(row.get("ts", "")):
                return _shape_eval(file_data) if "metrics_json" in file_data else {**_shape_eval(file_data), **{
                    k: v for k, v in file_data.items() if k in ("run_id", "suite", "metrics", "items", "gate")}}
        except Exception:
            pass
    if row:
        return _shape_eval(row)
    raise HTTPException(404, "No evaluation runs yet. POST /api/v1/evals/run to start one.")


@router.post("/evals/ab-test")
def evals_ab(body: ABBody, user: UserContext = Depends(get_current_user)) -> dict:
    if body.experiment not in ("retrieval", "prompt", "model"):
        raise HTTPException(422, "experiment must be retrieval|prompt|model")
    _require_oversight(user)
    try:
        from evals.ab_harness import run_experiment
    except Exception as e:
        raise HTTPException(503, f"A/B harness unavailable: {e}")
    db.audit(user, "evals.ab_test", body.experiment)
    return _call(run_experiment, body.experiment)


@router.get("/evals/ab-runs")
def evals_ab_runs(user: UserContext = Depends(get_current_user)) -> list[dict]:
    out = []
    for r in db.list_ab_runs():
        out.append({"run_id": r["run_id"], "ts": r["ts"], "experiment": r["experiment"], "variant_a": r["variant_a"],
                    "variant_b": r["variant_b"], "metrics_a": r["metrics_a_json"], "metrics_b": r["metrics_b_json"],
                    "items": r["items_json"] if user.role in OVERSIGHT_ROLES else []})  # A/B items are cross-desk
    return out


def _p95(vals: list[float]) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    return round(s[min(len(s) - 1, int(round(0.95 * (len(s) - 1))))], 1)


@router.get("/observability/finops")
def finops(user: UserContext = Depends(get_current_user)) -> dict:
    rows = db.list_llm_calls()
    n = len(rows)
    by_model: dict[str, dict] = {}
    by_desk: dict[str, dict] = {}
    for r in rows:
        m = by_model.setdefault(r["model"] or "unknown", {"model": r["model"] or "unknown", "requests": 0, "cost_usd": 0.0,
                                                          "tokens": 0})
        m["requests"] += 1
        m["cost_usd"] += r["cost_usd"] or 0
        m["tokens"] += (r["prompt_tokens"] or 0) + (r["completion_tokens"] or 0)
        d = by_desk.setdefault(r["desk_scope"] or "-", {"desk_scope": r["desk_scope"] or "-", "requests": 0,
                                                        "cost_usd": 0.0, "cache_hits": 0})
        d["requests"] += 1
        d["cost_usd"] += r["cost_usd"] or 0
        d["cache_hits"] += 1 if r["cache_hit"] else 0
    for v in list(by_model.values()) + list(by_desk.values()):
        v["cost_usd"] = round(v["cost_usd"], 6)
    return {"requests": n, "total_cost_usd": round(sum(r["cost_usd"] or 0 for r in rows), 6),
            "total_tokens": sum((r["prompt_tokens"] or 0) + (r["completion_tokens"] or 0) for r in rows),
            "cache_hit_rate": round(sum(1 for r in rows if r["cache_hit"]) / n, 4) if n else 0.0,
            "p95_latency_ms": _p95([r["latency_ms"] or 0 for r in rows if not r["cache_hit"]]),
            "by_model": sorted(by_model.values(), key=lambda x: -x["requests"]),
            "by_desk": sorted((d for d in by_desk.values() if user.role in OVERSIGHT_ROLES
                               or set(d["desk_scope"].split(",")) <= set(user.allowed_desks)), key=lambda x: -x["requests"])}
