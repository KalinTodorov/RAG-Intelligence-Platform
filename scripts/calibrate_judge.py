"""Judge calibration (ticket 13, human-gated; local only, never CI).

The 7B judge is noisy and self-lenient, so its faithfulness scores are
calibrated against ~20 human labels and the judge-human agreement is a
first-class artifact bounding how much those scores can be trusted.

Workflow:
  1. draft  — sample ANSWERED items from a live run report, fetch each
     item's answer + retrieved context (Langfuse trace ids -> ACL-scoped
     chunk text), re-run the judge to capture its claim decomposition and
     verdicts, and write eval/calibration-draft.json with
     human_supported: null.
  2. The agent reviews every claim against the context and proposes human
     labels in eval/calibration-v1.json (+ a readable review sheet).
  3. The USER reviews and approves the labeled sample (human gate, recorded
     in eval/README.md). Edits after approval require a new version.
  4. report — validate the approved sample, compute judge-human agreement,
     write eval/calibration-report.json.

Usage:
    uv run python scripts/calibrate_judge.py draft --run eval/runs/<name>.json [--limit 20]
    uv run python scripts/calibrate_judge.py report [--sample eval/calibration-v1.json]
"""

import argparse
import asyncio
import hashlib
import json
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import Settings
from app.evaljudge import (
    JUDGE_PROMPT_VERSION,
    CalibrationSample,
    agreement,
    validate_calibration,
)
from app.evalkit import EvalDataset
from app.evalrun import LangfuseTraceReader, build_judge_stack

ROOT = Path(__file__).resolve().parents[1]
LOCAL_PUBLIC_KEY = "pk-lf-local-dev"
LOCAL_SECRET_KEY = "sk-lf-local-dev"  # noqa: S105 - local-demo key, matches compose


async def draft(args: argparse.Namespace) -> int:
    report = json.loads(args.run.read_text(encoding="utf-8"))
    dataset = EvalDataset.model_validate_json((ROOT / "eval" / "dataset-v1.json").read_bytes())
    items_by_id = {item.id: item for item in dataset.items}
    # Answered items only (abstentions have no claims). Wrong answers on
    # unanswerable/acl_negative items come first — the most interesting
    # calibration evidence — then answerable items by id. Deterministic.
    answered = sorted(
        (i for i in report["items"] if not i["abstained"]),
        key=lambda i: (i["type"] == "answerable", i["item_id"]),
    )
    selected = answered[: args.limit]
    if not selected:
        sys.exit("error: the run has no answered items to calibrate on")

    settings = Settings()
    if settings.provider_mode != "ollama":
        sys.exit("error: draft needs the real judge (PROVIDER_MODE=ollama)")
    public_key = settings.langfuse_public_key or LOCAL_PUBLIC_KEY
    secret_key = settings.langfuse_secret_key or LOCAL_SECRET_KEY
    reader = LangfuseTraceReader(settings.langfuse_host, public_key, secret_key)
    stack = build_judge_stack(settings)

    sample_items: list[dict[str, Any]] = []
    try:
        for entry in selected:
            item = items_by_id[entry["item_id"]]
            trace = await reader.trace_output(entry["trace_id"])
            passages = await stack.context_reader.chunk_texts(
                [str(cid) for cid in trace.get("retrieved_chunk_ids", [])], item.caller
            )
            result = await stack.judge.judge(item.question, str(trace["answer"]), passages)
            if result.error is not None or not result.claims:
                print(f"  skip {item.id}: {result.error or 'no claims'}")
                continue
            sample_items.append(
                {
                    "item_id": item.id,
                    "question": item.question,
                    "answer": str(trace["answer"]),
                    "context": passages,
                    "claims": [
                        {
                            "claim": claim.claim,
                            "judge_supported": claim.supported,
                            "human_supported": None,
                        }
                        for claim in result.claims
                    ],
                }
            )
            print(
                f"  {len(sample_items)}/{len(selected)} {item.id} "
                f"judge_score={result.score:.2f} claims={len(result.claims)}",
                flush=True,
            )
    finally:
        await reader.aclose()
        await stack.aclose()

    sample = {
        "calibration_version": "1",
        "judge_model": settings.judge_model,
        "judge_prompt_version": JUDGE_PROMPT_VERSION,
        "source_run": report["run_name"],
        "dataset_sha256": report["dataset_sha256"],
        "items": sample_items,
    }
    args.out.write_text(json.dumps(sample, indent=2) + "\n", encoding="utf-8")
    print(f"\ndraft: {len(sample_items)} items -> {args.out}")
    print("next: agent proposes human_supported labels (calibration-v1.json),")
    print("      USER reviews and approves (human gate), then run `report`.")
    return 0


def report(args: argparse.Namespace) -> int:
    sample_bytes = args.sample.read_bytes()
    sample = CalibrationSample.model_validate_json(sample_bytes)
    problems = validate_calibration(sample)
    if problems:
        for problem in problems:
            print(f"  INVALID: {problem}")
        return 1
    metrics = agreement(sample)
    payload = {
        **asdict(metrics),
        "sample_sha256": hashlib.sha256(sample_bytes).hexdigest(),
        "calibration_version": sample.calibration_version,
        "judge_model": sample.judge_model,
        "judge_prompt_version": sample.judge_prompt_version,
        "source_run": sample.source_run,
        "dataset_sha256": sample.dataset_sha256,
        "computed_at": datetime.now(UTC).isoformat(),
    }
    args.out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"judge-human agreement ({metrics.item_count} items, {metrics.claim_count} claims):")
    print(f"  claim_agreement:        {metrics.claim_agreement:.3f}")
    print(f"  exact_item_match_rate:  {metrics.exact_item_match_rate:.3f}")
    print(f"  mean_abs_score_diff:    {metrics.mean_abs_score_diff:.3f}")
    print(f"  mean_score_bias:        {metrics.mean_score_bias:+.3f} (judge - human)")
    print(f"  report: {args.out}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    draft_parser = sub.add_parser("draft", help="draft the calibration sample from a live run")
    draft_parser.add_argument("--run", type=Path, required=True)
    draft_parser.add_argument("--limit", type=int, default=20)
    draft_parser.add_argument("--out", type=Path, default=ROOT / "eval" / "calibration-draft.json")
    report_parser = sub.add_parser("report", help="compute agreement on the approved sample")
    report_parser.add_argument("--sample", type=Path, default=ROOT / "eval" / "calibration-v1.json")
    report_parser.add_argument(
        "--out", type=Path, default=ROOT / "eval" / "calibration-report.json"
    )
    args = parser.parse_args()
    if args.command == "draft":
        return asyncio.run(draft(args))
    return report(args)


if __name__ == "__main__":
    sys.exit(main())
