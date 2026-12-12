"""Sync SQLite helpers (WAL, new connection per call => thread-safe) for audit, HITL, jobs, evals, FinOps, cache."""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from backend.app.config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_logs(id TEXT PRIMARY KEY, ts TEXT, user_id TEXT, role TEXT, action TEXT,
  resource TEXT, detail_json TEXT, trace_id TEXT);
CREATE TABLE IF NOT EXISTS hitl_approvals(approval_id TEXT PRIMARY KEY, thread_id TEXT, borrower_id TEXT, status TEXT,
  summary TEXT, memo_markdown TEXT, requested_by TEXT, decided_by TEXT, decision_comment TEXT, created_at TEXT, decided_at TEXT);
CREATE TABLE IF NOT EXISTS eval_runs(run_id TEXT PRIMARY KEY, ts TEXT, suite TEXT, config_json TEXT, metrics_json TEXT, items_json TEXT);
CREATE TABLE IF NOT EXISTS ab_runs(run_id TEXT PRIMARY KEY, ts TEXT, experiment TEXT, variant_a TEXT, variant_b TEXT,
  metrics_a_json TEXT, metrics_b_json TEXT, items_json TEXT);
CREATE TABLE IF NOT EXISTS jobs(job_id TEXT PRIMARY KEY, kind TEXT, status TEXT, progress INTEGER, detail_json TEXT,
  created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS llm_calls(id TEXT PRIMARY KEY, ts TEXT, trace_id TEXT, model TEXT, desk_scope TEXT,
  prompt_tokens INTEGER, completion_tokens INTEGER, cost_usd REAL, latency_ms REAL, cache_hit INTEGER);
CREATE TABLE IF NOT EXISTS semantic_cache(key TEXT PRIMARY KEY, desk_scope TEXT, query TEXT, response TEXT, created_at TEXT);
CREATE INDEX IF NOT EXISTS ix_audit_ts ON audit_logs(ts);
CREATE INDEX IF NOT EXISTS ix_llm_ts ON llm_calls(ts);
"""

_JSON_COLS = {"detail_json", "config_json", "metrics_json", "items_json", "metrics_a_json", "metrics_b_json"}


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _path() -> str:
    return str(getattr(settings, "sqlite_path", "data/covenantiq.db"))


def connect() -> sqlite3.Connection:
    p = Path(_path())
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=30000")
    return con


_initialised = False


def init_db() -> None:
    global _initialised
    con = connect()
    try:
        con.executescript(SCHEMA)
        con.commit()
    finally:
        con.close()
    _initialised = True


def _ensure() -> None:
    if not _initialised:
        init_db()


def _dumps(v: Any) -> str:
    return json.dumps(v, default=str)


def _row(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for k in list(d):
        if k in _JSON_COLS and isinstance(d[k], str):
            try:
                d[k] = json.loads(d[k])
            except Exception:
                pass
    if "cache_hit" in d and d["cache_hit"] is not None:
        d["cache_hit"] = bool(d["cache_hit"])
    return d


def execute(sql: str, params: tuple | list = ()) -> None:
    _ensure()
    con = connect()
    try:
        con.execute(sql, params)
        con.commit()
    finally:
        con.close()


def fetchall(sql: str, params: tuple | list = ()) -> list[dict]:
    _ensure()
    con = connect()
    try:
        return [_row(r) for r in con.execute(sql, params).fetchall()]
    finally:
        con.close()


def fetchone(sql: str, params: tuple | list = ()) -> dict | None:
    _ensure()
    con = connect()
    try:
        return _row(con.execute(sql, params).fetchone())
    finally:
        con.close()


def insert(table: str, row: dict) -> dict:
    row = {k: (_dumps(v) if k in _JSON_COLS and not isinstance(v, str) else v) for k, v in row.items()}
    cols = ",".join(row)
    qs = ",".join("?" for _ in row)
    execute(f"INSERT OR REPLACE INTO {table}({cols}) VALUES({qs})", list(row.values()))
    return row


# ---------------------------------------------------------------- audit
def audit(user: Any, action: str, resource: str = "", detail: dict | None = None, trace_id: str | None = None) -> str:
    """user may be a UserContext, dict, or None. Returns audit id. Never raises."""
    aid = "AUD-" + uuid.uuid4().hex[:12]
    try:
        uid = getattr(user, "user_id", None) or (user.get("user_id") if isinstance(user, dict) else None) or "system"
        role = getattr(user, "role", None) or (user.get("role") if isinstance(user, dict) else None) or "SYSTEM"
        insert("audit_logs", {"id": aid, "ts": now(), "user_id": uid, "role": role, "action": action,
                              "resource": resource, "detail_json": detail or {}, "trace_id": trace_id or ""})
    except Exception:
        pass
    return aid


def list_audit(limit: int = 100) -> list[dict]:
    return fetchall("SELECT * FROM audit_logs ORDER BY ts DESC LIMIT ?", (int(limit),))


# ---------------------------------------------------------------- HITL
def insert_hitl(approval_id: str, thread_id: str, borrower_id: str, summary: str, memo_markdown: str,
                requested_by: str, status: str = "PENDING") -> dict:
    return insert("hitl_approvals", {"approval_id": approval_id, "thread_id": thread_id, "borrower_id": borrower_id,
                                     "status": status, "summary": summary, "memo_markdown": memo_markdown,
                                     "requested_by": requested_by, "decided_by": None, "decision_comment": None,
                                     "created_at": now(), "decided_at": None})


def get_hitl(approval_id: str) -> dict | None:
    return fetchone("SELECT * FROM hitl_approvals WHERE approval_id=?", (approval_id,))


def list_hitl(status: str | None = None, requested_by: str | None = None, limit: int = 100) -> list[dict]:
    q, p = "SELECT * FROM hitl_approvals WHERE 1=1", []
    if status:
        q += " AND status=?"; p.append(status)
    if requested_by:
        q += " AND requested_by=?"; p.append(requested_by)
    q += " ORDER BY created_at DESC LIMIT ?"; p.append(int(limit))
    return fetchall(q, p)


def update_hitl(approval_id: str, status: str, decided_by: str, comment: str = "") -> bool:
    """Atomically claim a PENDING approval. Returns False if it was already decided (e.g. a concurrent decide)."""
    _ensure()
    con = connect()
    try:
        cur = con.execute("UPDATE hitl_approvals SET status=?, decided_by=?, decision_comment=?, decided_at=? "
                          "WHERE approval_id=? AND status='PENDING'", (status, decided_by, comment, now(), approval_id))
        con.commit()
        return cur.rowcount == 1
    finally:
        con.close()


# ---------------------------------------------------------------- jobs
def insert_job(kind: str, detail: dict | None = None) -> str:
    jid = "JOB-" + uuid.uuid4().hex[:10]
    ts = now()
    insert("jobs", {"job_id": jid, "kind": kind, "status": "queued", "progress": 0, "detail_json": detail or {},
                    "created_at": ts, "updated_at": ts})
    return jid


def update_job(job_id: str, status: str | None = None, progress: int | None = None, detail: Any = None) -> None:
    sets, p = ["updated_at=?"], [now()]
    if status is not None:
        sets.append("status=?"); p.append(status)
    if progress is not None:
        sets.append("progress=?"); p.append(int(progress))
    if detail is not None:  # merge so fields set at creation (e.g. requested_by) survive progress updates
        old = (get_job(job_id) or {}).get("detail_json")
        sets.append("detail_json=?"); p.append(_dumps({**old, **detail} if isinstance(old, dict) else detail))
    p.append(job_id)
    execute(f"UPDATE jobs SET {', '.join(sets)} WHERE job_id=?", p)


def get_job(job_id: str) -> dict | None:
    return fetchone("SELECT * FROM jobs WHERE job_id=?", (job_id,))


# ---------------------------------------------------------------- evals / ab
def insert_eval_run(suite: str, config: dict, metrics: dict, items: list, run_id: str | None = None) -> str:
    rid = run_id or "EVAL-" + uuid.uuid4().hex[:10]
    insert("eval_runs", {"run_id": rid, "ts": now(), "suite": suite, "config_json": config, "metrics_json": metrics,
                         "items_json": items})
    return rid


def latest_eval_run() -> dict | None:
    return fetchone("SELECT * FROM eval_runs ORDER BY ts DESC LIMIT 1")


def list_eval_runs(limit: int = 20) -> list[dict]:
    return fetchall("SELECT * FROM eval_runs ORDER BY ts DESC LIMIT ?", (int(limit),))


def insert_ab_run(experiment: str, variant_a: Any, variant_b: Any, metrics_a: dict, metrics_b: dict, items: list,
                  run_id: str | None = None) -> str:
    rid = run_id or "AB-" + uuid.uuid4().hex[:10]
    va = variant_a if isinstance(variant_a, str) else _dumps(variant_a)
    vb = variant_b if isinstance(variant_b, str) else _dumps(variant_b)
    insert("ab_runs", {"run_id": rid, "ts": now(), "experiment": experiment, "variant_a": va, "variant_b": vb,
                       "metrics_a_json": metrics_a, "metrics_b_json": metrics_b, "items_json": items})
    return rid


def list_ab_runs(limit: int = 20) -> list[dict]:
    return fetchall("SELECT * FROM ab_runs ORDER BY ts DESC LIMIT ?", (int(limit),))


# ---------------------------------------------------------------- llm calls / cache
def log_llm_call(trace_id: str, model: str, desk_scope: str, prompt_tokens: int, completion_tokens: int,
                 cost_usd: float, latency_ms: float, cache_hit: bool) -> None:
    try:
        insert("llm_calls", {"id": uuid.uuid4().hex, "ts": now(), "trace_id": trace_id or "", "model": model,
                             "desk_scope": desk_scope, "prompt_tokens": int(prompt_tokens or 0),
                             "completion_tokens": int(completion_tokens or 0), "cost_usd": float(cost_usd or 0.0),
                             "latency_ms": float(latency_ms or 0.0), "cache_hit": 1 if cache_hit else 0})
    except Exception:
        pass


def list_llm_calls(limit: int = 5000) -> list[dict]:
    return fetchall("SELECT * FROM llm_calls ORDER BY ts DESC LIMIT ?", (int(limit),))


def cache_get(key: str) -> dict | None:
    return fetchone("SELECT * FROM semantic_cache WHERE key=?", (key,))


def cache_put(key: str, desk_scope: str, query: str, response: str) -> None:
    try:
        insert("semantic_cache", {"key": key, "desk_scope": desk_scope, "query": query, "response": response,
                                  "created_at": now()})
    except Exception:
        pass


def cache_list_scope(desk_scope: str, limit: int = 500) -> list[dict]:
    return fetchall("SELECT * FROM semantic_cache WHERE desk_scope=? ORDER BY created_at DESC LIMIT ?",
                    (desk_scope, int(limit)))
