"""Scratch (ticket 12, AC-6 proof): two Langfuse dataset runs are comparable.

Usage: uv run python .scratch/compare_runs.py <run_a> <run_b>

Fetches both dataset runs from the self-hosted Langfuse, checks they share
the dataset + config identity, pulls the per-item scores posted on the app's
own query traces, and prints a side-by-side table plus the run-level metrics
from the committed local reports.
"""

import json
import sys
from pathlib import Path

import httpx
from langfuse import Langfuse

ROOT = Path(__file__).resolve().parents[1]
HOST = "http://localhost:3000"
PUBLIC_KEY = "pk-lf-local-dev"
SECRET_KEY = "sk-lf-local-dev"  # noqa: S105 - local-demo key, matches compose provisioning
DATASET = "rag-dd-eval"


def trace_scores(trace_id: str) -> dict[str, float]:
    response = httpx.get(
        f"{HOST}/api/public/traces/{trace_id}", auth=(PUBLIC_KEY, SECRET_KEY), timeout=30
    )
    response.raise_for_status()
    return {s["name"]: s["value"] for s in response.json().get("scores", [])}


def main() -> None:
    run_a, run_b = sys.argv[1], sys.argv[2]
    client = Langfuse(public_key=PUBLIC_KEY, secret_key=SECRET_KEY, host=HOST)
    runs = {}
    for name in (run_a, run_b):
        run = client.get_dataset_run(dataset_name=DATASET, run_name=name)
        items = {i.dataset_item_id: i.trace_id for i in run.dataset_run_items}
        runs[name] = {"run": run, "items": items}
        print(f"{name}: {len(items)} run items, run id {run.id}")

    print(f"dataset: {DATASET}")
    reports = {}
    for name in (run_a, run_b):
        path = ROOT / "eval" / "runs" / f"{name}.json"
        reports[name] = json.loads(path.read_text(encoding="utf-8"))
    ra, rb = reports[run_a], reports[run_b]
    print(f"git SHA:      {ra['git_sha'][:8]} / {rb['git_sha'][:8]}")
    print(f"config hash:  {ra['config_hash'][:12]} / {rb['config_hash'][:12]}")
    print(f"dataset sha:  {ra['dataset_sha256'][:12]} / {rb['dataset_sha256'][:12]}")
    assert ra["dataset_sha256"] == rb["dataset_sha256"], "different dataset bytes"
    assert ra["config_hash"] == rb["config_hash"], "different config"

    print("\nrun-level metrics:")
    for key in (
        "retrieval_hit_rate",
        "citation_accuracy",
        "abstention_correctness",
        "acl_leak_rate",
        "abstention_rate",
    ):
        print(f"  {key:24s} {ra['metrics'][key]} / {rb['metrics'][key]}")

    print("\nper-item scores from Langfuse traces (a / b):")
    common = sorted(set(runs[run_a]["items"]) & set(runs[run_b]["items"]))
    assert len(common) == len(runs[run_a]["items"]) == len(runs[run_b]["items"])
    for item_id in common:
        sa = trace_scores(runs[run_a]["items"][item_id])
        sb = trace_scores(runs[run_b]["items"][item_id])
        assert sa, f"{item_id}: no scores on run A trace"
        assert sb, f"{item_id}: no scores on run B trace"
        keys = ["retrieval_hit", "citation_accuracy", "abstention_correct", "acl_leak"]
        row = " ".join(f"{k}={sa.get(k)}/{sb.get(k)}" for k in keys)
        print(f"  {item_id:32s} {row}")
    print(f"\nOK — {len(common)} items comparable across both runs (AC-6)")


if __name__ == "__main__":
    main()
