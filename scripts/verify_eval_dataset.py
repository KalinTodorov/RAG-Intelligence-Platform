"""Verify the eval dataset against the frozen corpus (ticket 11).

Checks, in order: dataset structure (schema, personas, type invariants, ACL
reachability), corpus integrity (re-hash every fixture and EDGAR file against
the manifest), then EVERY gold passage verbatim against production parse +
chunk output (whitespace-collapsed, case-sensitive — the citation verifier's
rule), acl_negative passages absent from every document outside their gold
set, and unanswerable absent_probes absent from the whole corpus. Writes
eval/verification-report.json and exits non-zero on any violation.

Prerequisites: frozen manifest (scripts/freeze_corpus.py) and the downloaded
EDGAR corpus. Usage:

    uv run python scripts/verify_eval_dataset.py
"""

import argparse
import hashlib
import json
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from app.evalkit import (
    AbsenceQuery,
    CorpusDocument,
    CorpusManifest,
    EvalDataset,
    ExistenceQuery,
    ScanResult,
    absence_violations,
    build_queries,
    existence_violations,
    per_item_report,
    scan_document,
    validate_dataset,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def corpus_path(doc: CorpusDocument) -> Path:
    if doc.fixture_path:
        return PROJECT_ROOT / doc.fixture_path
    if doc.edgar is None:
        raise ValueError(f"corpus document {doc.corpus_key} has neither fixture nor EDGAR source")
    return PROJECT_ROOT / "data" / "edgar" / doc.edgar.filename


ScanTask = tuple[str, bytes, str, list[ExistenceQuery], list[AbsenceQuery]]


def scan_one(args: ScanTask) -> tuple[str, ScanResult]:
    key, data, filename, existence, absence = args
    return key, scan_document(data, filename, existence, absence)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=Path("eval/corpus-manifest.json"))
    parser.add_argument("--dataset", type=Path, default=Path("eval/dataset-v1.json"))
    parser.add_argument("--report", type=Path, default=Path("eval/verification-report.json"))
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()

    manifest_bytes = args.manifest.read_bytes()
    dataset_bytes = args.dataset.read_bytes()
    manifest = CorpusManifest.model_validate_json(manifest_bytes)
    dataset = EvalDataset.model_validate_json(dataset_bytes)

    violations: list[str] = [f"structure: {p}" for p in validate_dataset(dataset, manifest)]

    integrity: list[str] = []
    payloads: list[tuple[str, bytes, str]] = []
    for doc in manifest.documents:
        path = corpus_path(doc)
        if not path.exists():
            integrity.append(f"missing corpus file: {path}")
            continue
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != doc.sha256:
            integrity.append(f"hash mismatch vs frozen manifest: {doc.corpus_key}")
        payloads.append((doc.corpus_key, data, path.name))
    violations.extend(f"integrity: {p}" for p in integrity)

    existence, absence = build_queries(dataset)
    by_doc: dict[str, list[ExistenceQuery]] = {}
    for query in existence:
        by_doc.setdefault(query.corpus_key, []).append(query)

    print(
        f"verifying {len(dataset.items)} items against {len(payloads)} documents "
        f"({len(existence)} existence + {len(absence)} absence queries)"
    )
    scans: dict[str, ScanResult] = {}
    started = time.monotonic()
    tasks = [
        (key, data, filename, by_doc.get(key, []), absence) for key, data, filename in payloads
    ]
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for i, (key, result) in enumerate(pool.map(scan_one, tasks), start=1):
            scans[key] = result
            if i % 40 == 0 or i == len(tasks):
                print(f"  scanned {i}/{len(tasks)} documents ({time.monotonic() - started:.0f} s)")

    violations.extend(f"passage: {p}" for p in existence_violations(existence, scans))
    violations.extend(f"exclusivity: {p}" for p in absence_violations(absence, scans))

    report = {
        "verified_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "dataset_version": dataset.dataset_version,
        "dataset_sha256": hashlib.sha256(dataset_bytes).hexdigest(),
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "manifest_frozen_at": manifest.frozen_at,
        "documents_scanned": len(scans),
        "items_total": len(dataset.items),
        "by_type": dict(Counter(i.type for i in dataset.items)),
        "by_caller": dict(Counter(i.caller for i in dataset.items)),
        "existence_queries": len(existence),
        "absence_queries": len(absence),
        "scan_wall_clock_s": round(time.monotonic() - started, 1),
        "violations": violations,
        "per_item": per_item_report(dataset, violations),
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(f"\nby type: {report['by_type']}")
    print(f"by caller: {report['by_caller']}")
    print(f"report: {args.report}")
    if violations:
        print(f"\nFAILED — {len(violations)} violations:")
        for v in violations[:30]:
            print(f"  {v}")
        sys.exit(1)
    print(f"\nOK — all {len(dataset.items)} items verified against the frozen corpus")


if __name__ == "__main__":
    main()
