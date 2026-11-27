"""Freeze the eval corpus: pin corpus keys + SHA-256 hashes (ticket 11).

Reads the EDGAR manifest and the bulk-ingest report (every document must be
ready with a matching hash), hashes the committed fixtures and memos, and
writes eval/corpus-manifest.json. Fixtures must be byte-identical to EDGAR
entries — hash dedup makes ingest idempotent. Any problem fails the freeze
loudly; nothing downstream may run on an unfrozen corpus.

Prerequisites: corpus downloaded (scripts/download_edgar.py) and bulk-ingested
(scripts/bulk_ingest.py). Usage:

    uv run python scripts/freeze_corpus.py
"""

import argparse
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from app.edgar import parse_manifest
from app.evalkit import FileFacts, FreezeError, build_manifest

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def hash_files(directory: Path) -> dict[str, FileFacts]:
    facts: dict[str, FileFacts] = {}
    for path in sorted(directory.iterdir()):
        if not path.is_file():
            continue
        data = path.read_bytes()
        rel = path.relative_to(PROJECT_ROOT).as_posix()
        facts[rel] = FileFacts(sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data))
    return facts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edgar-manifest", type=Path, default=Path("data/edgar/manifest.json"))
    parser.add_argument(
        "--ingest-report", type=Path, default=Path("data/edgar/bulk-ingest-report.json")
    )
    parser.add_argument("--output", type=Path, default=Path("eval/corpus-manifest.json"))
    args = parser.parse_args()

    for path in (args.edgar_manifest, args.ingest_report):
        if not path.exists():
            sys.exit(f"error: {path} not found — run download_edgar.py and bulk_ingest.py first")

    edgar_entries = parse_manifest(json.loads(args.edgar_manifest.read_text(encoding="utf-8")))
    report = json.loads(args.ingest_report.read_text(encoding="utf-8"))
    ingest_records = {record["accession"]: record for record in report["documents"]}

    try:
        manifest = build_manifest(
            edgar_entries=edgar_entries,
            ingest_records=ingest_records,
            fixtures=hash_files(PROJECT_ROOT / "tests" / "fixtures" / "filings"),
            memos=hash_files(PROJECT_ROOT / "tests" / "fixtures" / "memos"),
            frozen_at=datetime.now(UTC).isoformat(timespec="seconds"),
        )
    except FreezeError as exc:
        sys.exit(str(exc))

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(manifest.model_dump(), indent=2) + "\n", encoding="utf-8")
    fixtures = sum(1 for d in manifest.documents if d.fixture_path and d.kind == "edgar")
    memos = sum(1 for d in manifest.documents if d.kind == "memo")
    print(
        f"froze {len(manifest.documents)} documents "
        f"({len(edgar_entries)} EDGAR, {fixtures} committed filing fixtures, {memos} memos)"
    )
    print(f"manifest: {args.output}")


if __name__ == "__main__":
    main()
