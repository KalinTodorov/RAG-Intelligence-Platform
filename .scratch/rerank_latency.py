"""Scratch: query-latency impact of the reranker (ticket 15 AC).

Reads committed run reports (rerank off vs on), fetches every item's query
trace from Langfuse REST, and reports p50/p95/max end-to-end query latency
plus the rerank span's own duration. Ids and durations only — no text.

Usage:
    uv run python .scratch/rerank_latency.py eval/runs/<off>.json eval/runs/<on>.json
"""

import json
import math
import sys
from pathlib import Path

import httpx

HOST = "http://localhost:3000"
KEYS = ("pk-lf-local-dev", "sk-lf-local-dev")


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p * len(ordered)) - 1)]


def stats(label: str, values: list[float]) -> None:
    if not values:
        print(f"  {label}: (none)")
        return
    print(
        f"  {label}: n={len(values)} "
        f"p50={percentile(values, 0.50):.2f}s "
        f"p95={percentile(values, 0.95):.2f}s "
        f"max={max(values):.2f}s mean={sum(values) / len(values):.2f}s"
    )


for path in sys.argv[1:]:
    report = json.loads(Path(path).read_text(encoding="utf-8"))
    print(f"{report['run_name']} (rerank_enabled={report['config']['rerank_enabled']})")
    query_latencies: list[float] = []
    rerank_latencies: list[float] = []
    for item in report["items"]:
        trace = httpx.get(
            f"{HOST}/api/public/traces/{item['trace_id']}", auth=KEYS, timeout=30
        ).json()
        query_latencies.append(float(trace["latency"]))
        observations = httpx.get(
            f"{HOST}/api/public/observations",
            params={"traceId": item["trace_id"], "limit": 100},
            auth=KEYS,
            timeout=30,
        ).json()["data"]
        rerank_latencies.extend(
            float(o["latency"])
            for o in observations
            if o["traceId"] == item["trace_id"]
            and o["name"] == "rerank"
            and o.get("latency") is not None
        )
    stats("query end-to-end", query_latencies)
    stats("rerank span", rerank_latencies)
