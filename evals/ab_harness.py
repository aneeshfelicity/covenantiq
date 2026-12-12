"""A/B experiments: retrieval | prompt | model. `python -m evals.ab_harness --experiment retrieval`."""
from __future__ import annotations

import argparse
import asyncio
import json
import time
import uuid
from statistics import mean

from evals.runner import _persist, aggregate, load_jsonl, score_golden

VARIANTS = {
    "retrieval": ("retrieval_mode", "naive_vector", "hybrid_rerank"),
    "prompt": ("prompt_version", "v1_baseline", "v2_grounded_strict"),
    "model": ("model_alias", "primary", "secondary"),
}


async def _arm(cases: list[dict], key: str, val: str) -> tuple[dict, list[dict]]:
    items = [await score_golden(c, {key: val}) for c in cases]
    m = aggregate(items)
    m["hit_at_5"] = round(mean(i["hit_at_5"] for i in items), 4) if items else 0.0
    m["mrr"] = round(mean(i["rr"] for i in items), 4) if items else 0.0
    return m, items


def retrieval_benchmark(mode: str, k: int = 5) -> tuple[dict, list[dict]]:
    """Section-level retrieval quality straight from the retriever (no agent shortcuts): hit@1, hit@k, MRR, latency."""
    from backend.app.rag.retriever import get_retriever
    from backend.app.security.auth import user_for_persona
    from backend.app.security.rls import scope_desks

    r, rows = get_retriever(), []
    for c in load_jsonl("retrieval_benchmark.jsonl"):
        t0 = time.perf_counter()
        hits = r.search(c["query"], scope_desks(user_for_persona(c["persona_id"])), mode=mode, top_k=k)
        ms = (time.perf_counter() - t0) * 1000
        rank = next((i for i, h in enumerate(hits, 1) if h.doc_id == c["doc_id"] and
                     c["section"].lower() in (h.section_path or "").lower()), None)
        rows.append({"id": c["id"], "rank": rank, "latency_ms": round(ms, 1)})
    n = len(rows) or 1
    lat = sorted(x["latency_ms"] for x in rows)
    return ({"sec_hit_at_1": round(sum(1 for x in rows if x["rank"] == 1) / n, 4),
             "sec_hit_at_5": round(sum(1 for x in rows if x["rank"]) / n, 4),
             "sec_mrr": round(sum(1 / x["rank"] for x in rows if x["rank"]) / n, 4),
             "retrieval_p95_ms": lat[int(0.95 * (len(lat) - 1))] if lat else 0.0}, rows)


async def run_experiment(experiment: str, limit: int | None = None) -> dict:
    key, a, b = VARIANTS[experiment]
    cases = load_jsonl("golden_covenant_qa.jsonl")[:limit]
    ma, ia = await _arm(cases, key, a)
    mb, ib = await _arm(cases, key, b)
    if experiment == "retrieval":
        ra, rows_a = retrieval_benchmark(a)
        rb, rows_b = retrieval_benchmark(b)
        ma.update(ra)
        mb.update(rb)
    items = [{"id": x["id"], "question": x["question"], "a_score": round((x["numerical_accuracy"] + x["citation_precision"]) / 2, 4),
              "b_score": round((y["numerical_accuracy"] + y["citation_precision"]) / 2, 4),
              "a_hit": x["hit_at_5"], "b_hit": y["hit_at_5"], "a_latency_ms": x["latency_ms"], "b_latency_ms": y["latency_ms"]}
             for x, y in zip(ia, ib)]
    run_id = f"ab-{uuid.uuid4().hex[:10]}"
    out = {"run_id": run_id, "experiment": experiment, "variant_a": a, "variant_b": b, "metrics_a": ma, "metrics_b": mb, "items": items}
    try:
        _persist("ab_runs", {"run_id": run_id, "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "experiment": experiment, "variant_a": a,
                             "variant_b": b, "metrics_a_json": json.dumps(ma), "metrics_b_json": json.dumps(mb),
                             "items_json": json.dumps(items)})
    except Exception as exc:  # noqa: BLE001
        print("warn: sqlite persist failed:", exc)
    try:
        from backend.app.observability import mlflow_client

        for name, m in ((a, ma), (b, mb)):
            mlflow_client.log_eval_run(f"ab-{experiment}-{name}", params={"experiment": experiment, key: name}, metrics=m)
    except Exception:  # noqa: BLE001,S110
        pass
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--experiment", default="retrieval", choices=list(VARIANTS))
    ap.add_argument("--limit", type=int)
    a = ap.parse_args()
    out = asyncio.run(run_experiment(a.experiment, a.limit))
    print(json.dumps({k: out[k] for k in ("run_id", "experiment", "variant_a", "variant_b", "metrics_a", "metrics_b")}, indent=2))


if __name__ == "__main__":
    main()
