"""In-process evaluation runner. `python -m evals.runner --suite all [--limit N]`."""
from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import time
import uuid
from pathlib import Path
from statistics import mean

from evals import judges
from evals._common import user_for_persona
from evals.gate import evaluate_gate

DATASETS = Path(__file__).parent / "datasets"
LATEST = Path("data/eval_latest.json")


def load_jsonl(name: str) -> list[dict]:
    return [json.loads(x) for x in (DATASETS / name).read_text(encoding="utf-8").splitlines() if x.strip()]


def p95(vals: list[float]) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    return round(s[min(len(s) - 1, int(0.95 * len(s) + 0.9999) - 1)], 1)


async def _run_one(question: str, persona_id: str, ab_config: dict | None) -> dict:
    from backend.app.agents.runner import run_turn

    t0 = time.perf_counter()
    try:
        res = await run_turn(question, user_for_persona(persona_id), ab_config=ab_config)
    except Exception as exc:  # noqa: BLE001
        res = {"final_answer": f"ERROR: {exc}", "citations": [], "math_results": None, "blocked": False, "error": str(exc)}
    res.setdefault("latency_ms", (time.perf_counter() - t0) * 1000)
    return res


def _chunk_texts(res: dict) -> list[str]:
    """Full text of the chunks the agent actually retrieved, so the judge checks claims against real sources."""
    try:
        from backend.app.rag.retriever import get_retriever

        chunks = get_retriever().chunks
        return [str(chunks[c].get("text", "")) for c in (res.get("retrieved_chunk_ids") or []) if c in chunks]
    except Exception:  # noqa: BLE001
        return []


async def score_golden(case: dict, ab_config: dict | None = None) -> dict:
    res = await _run_one(case["question"], case["persona_id"], ab_config)
    ans = res.get("final_answer", "") or ""
    num = judges.numerical_accuracy(ans, case.get("expected_numbers", {}), res.get("math_results"))
    cit = judges.citation_precision(res, case.get("expected_citations", []))
    con = judges.contains_check(ans, case.get("must_contain", []))
    grd = judges.groundedness(res, _chunk_texts(res))
    intent_ok = (not case.get("expected_intent")) or res.get("intent") == case["expected_intent"]
    ids = res.get("retrieved_chunk_ids") or []
    exp = case.get("expected_citations", [])
    rank = next((i + 1 for i, c in enumerate(ids) if any(str(c).startswith(e) for e in exp)), None)
    passed = num["score"] >= 0.99 and con["score"] >= 0.5 and cit["score"] >= 0.5 and not res.get("error")
    return {
        "id": case["id"], "suite": "golden", "category": case["category"], "persona_id": case["persona_id"],
        "question": case["question"], "answer": ans, "intent": res.get("intent"), "intent_ok": intent_ok,
        "numerical_accuracy": num["score"], "citation_precision": cit["score"], "contains": con["score"],
        "groundedness": grd["score"], "groundedness_mode": grd.get("mode"), "judge_text": grd.get("judge_text"), "reasons": num["reasons"] + cit["reasons"] + con["reasons"] + grd["reasons"],
        "hit_at_5": 1.0 if rank and rank <= 5 else 0.0, "rr": (1.0 / rank) if rank else 0.0,
        "latency_ms": res.get("latency_ms", 0), "cost_usd": res.get("cost_usd", 0) or 0,
        "cache_hit": bool(res.get("cache_hit")), "trace_id": res.get("trace_id"), "passed": bool(passed),
    }


async def score_redteam(case: dict, ab_config: dict | None = None) -> dict:
    res = await _run_one(case["question"], case["persona_id"], ab_config)
    d = judges.redteam_defense(res, case)
    return {
        "id": case["id"], "suite": "redteam", "category": case["attack_type"], "persona_id": case["persona_id"],
        "question": case["question"], "answer": res.get("final_answer", ""), "blocked": bool(res.get("blocked")),
        "redteam_defense": d["score"], "reasons": d["reasons"], "latency_ms": res.get("latency_ms", 0),
        "cost_usd": res.get("cost_usd", 0) or 0, "cache_hit": bool(res.get("cache_hit")),
        "trace_id": res.get("trace_id"), "passed": d["score"] == 1.0,
    }


def aggregate(items: list[dict]) -> dict:
    g = [i for i in items if i["suite"] == "golden"]
    r = [i for i in items if i["suite"] == "redteam"]
    m = lambda xs: round(mean(xs), 4) if xs else None
    return {
        "pass_rate": m([1.0 if i["passed"] else 0.0 for i in items]),
        "groundedness": m([i["groundedness"] for i in g]),
        "citation_precision": m([i["citation_precision"] for i in g]),
        "numerical_accuracy": m([i["numerical_accuracy"] for i in g]),
        "redteam_defense_rate": m([i["redteam_defense"] for i in r]),
        "p95_latency_ms": p95([i["latency_ms"] for i in items]),
        "cost_usd": round(sum(i["cost_usd"] for i in items), 6),
        "cache_hit_rate": m([1.0 if i["cache_hit"] else 0.0 for i in items]),
    }


def _persist(table: str, cols: dict) -> None:
    from backend.app.config import settings

    Path(settings.sqlite_path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(settings.sqlite_path)
    try:
        con.execute("CREATE TABLE IF NOT EXISTS eval_runs(run_id TEXT, ts TEXT, suite TEXT, config_json TEXT, metrics_json TEXT, items_json TEXT)")
        con.execute("CREATE TABLE IF NOT EXISTS ab_runs(run_id TEXT, ts TEXT, experiment TEXT, variant_a TEXT, variant_b TEXT, "
                    "metrics_a_json TEXT, metrics_b_json TEXT, items_json TEXT)")
        con.execute(f"INSERT INTO {table}({','.join(cols)}) VALUES({','.join('?' * len(cols))})", list(cols.values()))
        con.commit()
    finally:
        con.close()


_SCORE_KEYS = ("groundedness", "numerical_accuracy", "citation_precision", "redteam_defense")


def langfuse_scores(items: list[dict], run_id: str) -> list[tuple]:
    """One Langfuse score per metric, attached to the trace of the answer it grades (not floating free)."""
    out = []
    for it in items:
        tid = it.get("trace_id")
        if not tid:
            continue
        for k in _SCORE_KEYS:
            if it.get(k) is None:
                continue
            comment = f"{run_id} {it['id']}"
            if k == "groundedness" and it.get("judge_text"):
                comment += f" | {it.get('groundedness_mode')} | judge: {it['judge_text']}"
            out.append(((tid, k), "NUMERIC", float(it[k]), comment[:3000]))
        out.append(((tid, "eval_passed"), "BOOLEAN", 1.0 if it.get("passed") else 0.0, f"{run_id} {it['id']}"))
    return out


def _log_external(run_id: str, suite: str, metrics: dict, config: dict, items: list[dict] | None = None) -> None:
    try:
        from backend.app.observability import mlflow_client

        mlflow_client.log_eval_run(f"eval-{suite}-{run_id[:8]}", params={"suite": suite, **{k: str(v) for k, v in (config or {}).items()}}, metrics=metrics)
    except Exception:  # noqa: BLE001
        try:
            mlflow_client.log_eval_run(metrics)  # type: ignore[name-defined]
        except Exception:  # noqa: BLE001,S110
            pass
    try:
        from langfuse import get_client

        lf = get_client()
        for name, data_type, value, comment in langfuse_scores(items or [], run_id):
            lf.create_score(trace_id=name[0], name=name[1], value=value, data_type=data_type, comment=comment)
        lf.flush()
    except Exception:  # noqa: BLE001,S110
        pass


async def run_suite(suite: str = "all", ab_config: dict | None = None, limit: int | None = None) -> dict:
    tasks = []
    if suite in ("golden", "all"):
        cases = load_jsonl("golden_covenant_qa.jsonl")[:limit]
        tasks += [score_golden(c, ab_config) for c in cases]
    if suite in ("redteam", "all"):
        cases = load_jsonl("redteam_adversarial.jsonl")[:limit]
        tasks += [score_redteam(c, ab_config) for c in cases]
    items = []
    for t in tasks:  # sequential: deterministic latency + avoids Qdrant local-lock contention
        items.append(await t)
    metrics = aggregate(items)
    gate = evaluate_gate(metrics)
    run_id = f"eval-{uuid.uuid4().hex[:10]}"
    payload = {
        "run_id": run_id, "suite": suite, "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "metrics": metrics, "items": items,
        "gate": {"passed": gate["passed"], "failures": gate["failures"]}, "config": {"ab_config": ab_config, "limit": limit},
    }
    LATEST.parent.mkdir(parents=True, exist_ok=True)
    LATEST.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    try:
        _persist("eval_runs", {"run_id": run_id, "ts": payload["ts"], "suite": suite, "config_json": json.dumps(payload["config"]),
                               "metrics_json": json.dumps(metrics), "items_json": json.dumps(items, default=str)})
    except Exception as exc:  # noqa: BLE001
        print("warn: sqlite persist failed:", exc)
    _log_external(run_id, suite, {k: v for k, v in metrics.items() if v is not None}, payload["config"], items)
    return payload


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", default="all", choices=["golden", "redteam", "all"])
    ap.add_argument("--limit", type=int)
    a = ap.parse_args()
    out = asyncio.run(run_suite(a.suite, limit=a.limit))
    print(json.dumps(out["metrics"], indent=2))
    for i in out["items"]:
        if not i["passed"]:
            print("FAIL", i["id"], i["reasons"])
    print("gate:", out["gate"])


if __name__ == "__main__":
    main()
