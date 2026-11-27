"""Scratch: verify a dataset run's Langfuse recording (items + scores).

Per-item scores are read from the app's own query traces over REST. Run-level
scores are trace-less and the REST scores API never lists them, so they are
verified in ClickHouse — the documented source of truth (eval/README.md).

Usage: uv run python .scratch/check_run_recording.py <run_name>
"""

import subprocess
import sys

import httpx
from langfuse import Langfuse

HOST = "http://localhost:3000"
KEYS = ("pk-lf-local-dev", "sk-lf-local-dev")
CLICKHOUSE_CONTAINER = "rag-dd-platform-langfuse-clickhouse-1"

run_name = sys.argv[1]
client = Langfuse(public_key=KEYS[0], secret_key=KEYS[1], host=HOST)
run = client.get_dataset_run(dataset_name="rag-dd-eval", run_name=run_name)
items = run.dataset_run_items
print(f"run {run_name}: id={run.id} items={len(items)}")
sample = items[0]
trace = httpx.get(f"{HOST}/api/public/traces/{sample.trace_id}", auth=KEYS, timeout=30).json()
scores = {s["name"]: s["value"] for s in trace.get("scores", [])}
print(f"sample item {sample.dataset_item_id} -> trace {sample.trace_id}")
print(f"  trace scores: {scores}")
query = (
    "SELECT name, count() AS n, any(value) AS value FROM scores "
    "WHERE dataset_run_id = {run_id:String} GROUP BY name ORDER BY name"
)
rows = subprocess.run(
    [
        "docker",
        "exec",
        CLICKHOUSE_CONTAINER,
        "clickhouse-client",
        f"--param_run_id={run.id}",
        "--query",
        query,
    ],
    capture_output=True,
    text=True,
    check=True,
).stdout
print("run-level scores (ClickHouse: name, count, value):")
print(rows.rstrip())
