"""Distill the raw AC-1 bulk-ingest report into committed evidence (ticket 16).

The raw report (data/edgar/ac1-bulk-ingest-report.json, git-ignored with the
corpus) carries every per-probe record (~1 MB). The committed evidence keeps
ids + stats (AC-9: no document text or prompts — the one question string is
the approved public dataset item ans-aapl-fy24-segments): status counts,
probe percentiles per endpoint (including the query path), query outcomes,
upload-latency baseline, and the per-document accession -> document_id +
sha256 + status join.

Usage:
    uv run python .scratch/distill_ac1_report.py
"""

import json
import subprocess
from pathlib import Path

RAW = Path("data/edgar/ac1-bulk-ingest-report.json")
TAIL = Path("data/edgar/ac1-query-tail.json")
OUT = Path("eval/ac1-bulk-ingest-report.json")


def main() -> None:
    report = json.loads(RAW.read_text(encoding="utf-8"))
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    distilled = {
        "evidence": "AC-1 re-verification through the query path (ticket 16)",
        "git_sha": sha,
        "stack": (
            "disposable isolated compose project rag-ac1 (docker-compose.ac1.yml): "
            "fresh volumes, api :8001, shared main-stack Ollama, Langfuse off; "
            "frozen main-stack corpus untouched"
        ),
        "api": report["api"],
        "persona": report["persona"],
        "started_at": report["started_at"],
        "documents_total": report["documents_total"],
        "status_counts": report["status_counts"],
        "ingestion_note": (
            "320 uploads = 311 genuinely new ingest jobs + 9 dedup reuses of the "
            "byte-identical committed filing fixtures (the corpus manifest's "
            "fixture_path entries with EDGAR twins: AAPL/AMD/IBM x 3 fiscal years). "
            "The 2026-11-27 run predates upload_status persistence; the reuse set is "
            "exactly those 9 manifest accessions. Later runs record upload_status "
            "per document ('ready' at upload = dedup reuse)."
        ),
        "wall_clock_s": report["wall_clock_s"],
        "upload_phase_s": report["upload_phase_s"],
        "upload": report["upload"],
        "probe": report["probe"],
        "probe_question": report["probe_question"],
        "query_outcomes": report["query_outcomes"],
        "blocked_records": report.get("blocked_records", []),
        "server_side_tail_analysis": (
            json.loads(TAIL.read_text(encoding="utf-8")) if TAIL.exists() else None
        ),
        "evidence_note": (
            "The 2026-11-27 run predates blocked-record persistence in the raw report; "
            "server_side_tail_analysis (captured from the api logs before teardown) "
            "records the four blocked query events with request ids and true server "
            "durations. Later runs persist blocked_records directly."
            if TAIL.exists() and "blocked_records" not in report
            else None
        ),
        "max_probe_latency_ms": report["max_probe_latency_ms"],
        "max_query_latency_ms": report["max_query_latency_ms"],
        "documents": [
            {
                "accession": d["accession"],
                "sha256": d["sha256"],
                "document_id": d.get("document_id"),
                "status": d["status"],
                # Present in runs after the ticket-16 review fix: "ready" at
                # upload = dedup reuse (no new ingestion work).
                **({"upload_status": d["upload_status"]} if "upload_status" in d else {}),
            }
            for d in report["documents"]
        ],
    }
    OUT.write_text(json.dumps(distilled, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")
    print(f"status counts: {distilled['status_counts']}")
    print(f"blocked total: {distilled['probe']['blocked_total']}")
    print(f"query outcomes: {distilled['query_outcomes']}")


if __name__ == "__main__":
    main()
