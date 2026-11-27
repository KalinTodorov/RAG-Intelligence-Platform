"""Live eval run against the running compose stack (local only, never CI).

Drives the HTTP API seam — the same POST /v1/query path as the demo — over
the frozen 323-document corpus with the approved gold dataset, computes the
deterministic metrics, and records the run as a Langfuse dataset run tagged
with the git SHA + config hash (per-item scores on the app's own query
traces, run-level metric scores on the run). acl_leak_rate is a HARD gate:
any leak fails the run regardless of every other score.

Prerequisites: docker compose up (healthy), identity setup (setup_keys.py,
seed.py), models pulled, and the frozen corpus ingested (download_edgar.py +
bulk_ingest.py + ingest_fixtures.py). Langfuse uses the compose-provisioned
local-demo identity (settings override). The live corpus must match the
freeze EXACTLY — leftover proof documents or missing fixtures fail
resolution before any question is asked.

Usage:
    uv run python scripts/run_eval.py [--top-k 8] [--run-name NAME]

Quality thresholds: if eval/thresholds.json exists (proposed from the first
baseline, user-approved), the run is also gated on it. The report lands in
eval/runs/<run_name>.json; exit code 1 on any gate violation.
"""

import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import httpx
import jwt
from langfuse import Langfuse

from app.config import Settings
from app.evalkit import CorpusManifest, EvalDataset
from app.evalrun import (
    ItemScore,
    LangfuseRunRecorder,
    LangfuseTraceReader,
    build_judge_stack,
    config_from_settings,
    config_hash,
    run_eval,
)
from app.personas import PERSONAS, persona_claims

ROOT = Path(__file__).resolve().parents[1]
API = "http://localhost:8000"
DATASET_NAME = "rag-dd-eval"
# Local-demo Langfuse identity, matching the compose provisioning — the same
# convention as scripts/verify_tracing.py. Settings override when configured.
LOCAL_PUBLIC_KEY = "pk-lf-local-dev"
LOCAL_SECRET_KEY = "sk-lf-local-dev"  # noqa: S105 - local-demo key, matches compose


def git_identity() -> tuple[str, bool]:
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    dirty = bool(
        subprocess.run(
            ["git", "status", "--porcelain"],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    )
    return sha, dirty


def mint_tokens() -> dict[str, str]:
    key_path = Path("keys/jwt_private.pem")
    if not key_path.exists():
        sys.exit("error: run scripts/setup_keys.py first (no demo private key)")
    pem = key_path.read_text(encoding="utf-8")
    return {
        key: jwt.encode(persona_claims(key, ttl_hours=6), pem, algorithm="RS256")
        for key in PERSONAS
    }


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--top-k", type=int, default=8)
    parser.add_argument("--dataset", type=Path, default=ROOT / "eval" / "dataset-v1.json")
    parser.add_argument("--run-name", default=None)
    args = parser.parse_args()

    settings = Settings()
    langfuse_host = settings.langfuse_host
    public_key = settings.langfuse_public_key or LOCAL_PUBLIC_KEY
    secret_key = settings.langfuse_secret_key or LOCAL_SECRET_KEY

    dataset_bytes = args.dataset.read_bytes()
    dataset = EvalDataset.model_validate_json(dataset_bytes)
    manifest_bytes = (ROOT / "eval" / "corpus-manifest.json").read_bytes()
    manifest = CorpusManifest.model_validate_json(manifest_bytes)
    dataset_sha256 = hashlib.sha256(dataset_bytes).hexdigest()
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()

    sha, dirty = git_identity()
    config = config_from_settings(settings, top_k=args.top_k)
    fingerprint = config_hash(config)
    started = datetime.now(UTC)
    run_name = args.run_name or (
        f"eval-v{dataset.dataset_version}-{sha[:8]}-{fingerprint[:8]}-{started:%Y%m%dT%H%M%SZ}"
    )
    if dirty:
        print(f"warning: working tree is dirty at {sha[:8]} — the run records the exact SHA")

    thresholds_path = ROOT / "eval" / "thresholds.json"
    thresholds = (
        json.loads(thresholds_path.read_text(encoding="utf-8"))
        if thresholds_path.exists()
        else None
    )

    tokens = mint_tokens()
    print(f"run {run_name}: {len(dataset.items)} items, top_k={args.top_k}, git {sha[:8]}")
    async with httpx.AsyncClient(base_url=API, timeout=600.0) as client:
        ready = await client.get("/readyz")
        if ready.status_code != 200:
            sys.exit(f"error: API not ready ({ready.status_code}) — is the compose stack up?")
        reader = LangfuseTraceReader(langfuse_host, public_key, secret_key)
        langfuse = Langfuse(public_key=public_key, secret_key=secret_key, host=langfuse_host)
        # The faithfulness judge (ticket 13): the same local 7B by default,
        # bound to judge_model; fake mode uses the deterministic stand-in.
        # Its context comes from a read-only ACL-scoped chunk-text fetch.
        stack = build_judge_stack(settings)
        recorder = LangfuseRunRecorder(
            langfuse,
            dataset_name=DATASET_NAME,
            run_name=run_name,
            run_metadata={
                "git_sha": sha,
                "git_dirty": dirty,
                "config_hash": fingerprint,
                "config": config,
                "dataset_version": dataset.dataset_version,
                "dataset_sha256": dataset_sha256,
                "manifest_sha256": manifest_sha256,
                "top_k": args.top_k,
            },
            run_description=(
                f"rag-dd-platform eval: dataset v{dataset.dataset_version} "
                f"({len(dataset.items)} items), git {sha[:8]}, config {fingerprint[:8]}"
            ),
        )
        await recorder.start(dataset)

        done: list[ItemScore] = []

        def progress(score: ItemScore) -> None:
            flags = []
            if score.leaked:
                flags.append("LEAK")
            if not score.abstention_correct:
                flags.append("abstention-mismatch")
            if score.judge_error:
                flags.append(score.judge_error)
            suffix = f" [{' '.join(flags)}]" if flags else ""
            faith = (
                f" faithfulness={score.faithfulness:.2f}" if score.faithfulness is not None else ""
            )
            print(
                f"  {len(done) + 1}/{len(dataset.items)} {score.item_id} "
                f"abstained={score.abstained} citations={score.citation_count}{faith}{suffix}",
                flush=True,
            )
            done.append(score)

        try:
            report = await run_eval(
                client,
                dataset=dataset,
                manifest=manifest,
                tokens=tokens,
                trace_reader=reader,
                recorder=recorder,
                run_name=run_name,
                git_sha=sha,
                git_dirty=dirty,
                config=config,
                dataset_sha256=dataset_sha256,
                manifest_sha256=manifest_sha256,
                top_k=args.top_k,
                thresholds=thresholds,
                on_item=progress,
                judge=stack.judge,
                context_reader=stack.context_reader,
            )
        finally:
            await reader.aclose()
            await stack.aclose()
            langfuse.flush()

    runs_dir = ROOT / "eval" / "runs"
    runs_dir.mkdir(exist_ok=True)
    report_path = runs_dir / f"{run_name}.json"
    report_path.write_text(json.dumps(asdict(report), indent=2) + "\n", encoding="utf-8")

    metrics = report.metrics
    print(f"\n{'PASS' if report.passed else 'FAIL'} — {run_name} ({report.duration_s}s)")
    print(f"  retrieval_hit_rate@{report.top_k}: {metrics.retrieval_hit_rate}")
    print(f"  citation_accuracy:        {metrics.citation_accuracy}")
    print(f"  abstention_correctness:   {metrics.abstention_correctness}")
    print(f"  acl_leak_rate (gate = 0): {metrics.acl_leak_rate}")
    print(f"  abstention_rate (tracked):{metrics.abstention_rate} {metrics.abstention_by_type}")
    print(
        f"  faithfulness (tracked):   {metrics.faithfulness} "
        f"(judged {metrics.judged_count}/{metrics.item_count})"
    )
    for violation in report.gate_violations:
        print(f"  LEAK: {violation}")
    for violation in report.threshold_violations:
        print(f"  THRESHOLD: {violation}")
    print(f"  report: {report_path}")
    print(f"  Langfuse dataset run: {langfuse_host} (dataset {DATASET_NAME!r})")
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
