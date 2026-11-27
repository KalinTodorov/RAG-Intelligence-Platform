"""Bulk-ingest the EDGAR corpus through the NORMAL upload path (ticket 10, AC-1).

Uploads every manifest filing via POST /v1/documents, tracks every job to a
terminal state (ready or failed), and — concurrently with the whole run —
probes GET /healthz, GET /v1/documents, and GET /v1/jobs/{id}, recording each
probe's latency. A probe is "blocked" if it errors, times out, returns a
non-200, or exceeds --max-probe-latency-ms. The report JSON pairs every
document id with its manifest content hash (the freeze ticket's input) and
records wall-clock cost, so the bulk claim is honest about this hardware.

Ticket 16 (AC-1 re-verification) adds the QUERY-PATH probe: a concurrent
POST /v1/query loop (--probe-question, an approved dataset item) runs through
the whole ingestion, judged against its own --max-query-latency-ms budget —
a real query embeds, retrieves, generates, and verifies, so the cheap
endpoints' 5 s budget would misclassify every healthy query as blocked.
Per-upload latencies are recorded too (the NFR-5 upload baseline).

Dedup note: re-uploading already-ready content reuses the document WITHOUT
re-ingesting, so a responsiveness proof needs genuinely new documents — run
against a fresh stack (docker-compose.ac1.yml: disposable isolated project,
shared Ollama, alternate ports) or a fresh database.

Prerequisites: docker compose up (healthy), identity setup, models pulled,
corpus downloaded (scripts/download_edgar.py). Usage:

    uv run python scripts/bulk_ingest.py
"""

import argparse
import asyncio
import contextlib
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import jwt

from app.edgar import (
    ManifestEntry,
    blocked_records,
    latency_summary,
    parse_manifest,
    probe_stats,
    query_outcomes,
)
from app.personas import PERSONAS, persona_claims

TERMINAL = frozenset({"ready", "failed"})

# The approved dataset item ans-aapl-fy24-segments (caller member-a): its gold
# document is a committed fixture, so the probe question is answerable from
# the first fixture ingest and stays grounded as the EDGAR corpus grows.
DEFAULT_PROBE_QUESTION = (
    "What are Apple's reportable segments according to its fiscal 2024 Form 10-K?"
)
# Per-probe tail flag ~1.6x the measured idle query p95 (12.48 s, ticket 15).
# The NFR-5 target is p95-based (<= 15 s, defined from the ticket-16 measured
# baselines: README "Latency targets"); this stricter per-request budget only
# classifies individual probes during the run.
DEFAULT_MAX_QUERY_LATENCY_MS = 20_000.0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=Path("data/edgar/manifest.json"))
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--persona", default="member-a", choices=sorted(PERSONAS))
    parser.add_argument("--upload-concurrency", type=int, default=8)
    parser.add_argument("--probe-interval", type=float, default=0.5)
    parser.add_argument("--max-probe-latency-ms", type=float, default=5000.0)
    parser.add_argument("--probe-question", default=DEFAULT_PROBE_QUESTION)
    parser.add_argument("--max-query-latency-ms", type=float, default=DEFAULT_MAX_QUERY_LATENCY_MS)
    parser.add_argument("--query-probe-interval", type=float, default=1.0)
    parser.add_argument("--job-timeout", type=float, default=7200.0)
    parser.add_argument("--report", type=Path, default=Path("data/edgar/bulk-ingest-report.json"))
    return parser.parse_args()


def mint_token(persona_key: str) -> str:
    key_path = Path("keys/jwt_private.pem")
    if not key_path.exists():
        sys.exit("error: run scripts/setup_keys.py first (no demo private key)")
    return jwt.encode(
        persona_claims(persona_key, ttl_hours=6),
        key_path.read_text(encoding="utf-8"),
        algorithm="RS256",
    )


def _probe_record(
    endpoint: str, started: float, status: int | None, error: str | None
) -> dict[str, Any]:
    """The shared probe record shape (both probe classes)."""
    return {
        "endpoint": endpoint,
        "ms": round((time.monotonic() - started) * 1000, 1),
        "status": status,
        "error": error,
    }


async def _wait_or_stop(stop: asyncio.Event, interval: float) -> None:
    """Idle between probe rounds; a stop() cuts the wait short."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=interval)


class Probe:
    """Exercises list/jobs/healthz DURING ingestion and records latencies."""

    def __init__(self, client: httpx.AsyncClient, headers: dict[str, str], interval: float) -> None:
        self._client = client
        self._headers = headers
        self._interval = interval
        self._job_ids: list[str] = []
        self._cursor = 0
        self.records: list[dict[str, Any]] = []
        self._stop = asyncio.Event()

    def add_job(self, job_id: str) -> None:
        self._job_ids.append(job_id)

    async def _hit(self, endpoint: str, url: str, headers: dict[str, str] | None) -> None:
        started = time.monotonic()
        status: int | None = None
        error: str | None = None
        try:
            response = await self._client.get(url, headers=headers)
            status = response.status_code
        except httpx.HTTPError as exc:
            error = type(exc).__name__
        self.records.append(_probe_record(endpoint, started, status, error))

    async def run(self) -> None:
        while not self._stop.is_set():
            await self._hit("healthz", "/healthz", None)
            await self._hit("list", "/v1/documents", self._headers)
            if self._job_ids:
                job_id = self._job_ids[self._cursor % len(self._job_ids)]
                self._cursor += 1
                await self._hit("jobs", f"/v1/jobs/{job_id}", self._headers)
            await _wait_or_stop(self._stop, self._interval)

    def stop(self) -> None:
        self._stop.set()


class QueryProbe:
    """POST /v1/query DURING ingestion — the AC-1 query-path probe (ticket 16).

    Runs as its own task so the cheap probes keep their sampling density: one
    query in flight at a time, sequentially, each recorded with latency and
    outcome (answered / abstained are both healthy; the abstained flag and
    citation count come from the response body). The per-request timeout sits
    above the latency budget so the BUDGET classifies a slow query, not the
    transport.
    """

    def __init__(
        self,
        client: httpx.AsyncClient,
        headers: dict[str, str],
        question: str,
        budget_ms: float,
        interval: float,
    ) -> None:
        self._client = client
        self._headers = headers
        self._question = question
        # Transport ceiling well above the budget so the BUDGET classifies a
        # slow query, not the transport: the ticket-16 run's 30 s ceiling cut
        # off two queries the server completed at 39-40 s (cold-start tail).
        self._timeout_s = budget_ms / 1000.0 + 30.0
        self._interval = interval
        self.records: list[dict[str, Any]] = []
        self._stop = asyncio.Event()

    async def run(self) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            status: int | None = None
            error: str | None = None
            abstained: bool | None = None
            citations: int | None = None
            try:
                response = await self._client.post(
                    "/v1/query",
                    headers=self._headers,
                    json={"question": self._question},
                    timeout=self._timeout_s,
                )
                status = response.status_code
                if status == 200:
                    body = response.json()
                    # .get, not []: a 200 without a readable abstained flag is
                    # recorded as failed by query_outcomes, never a KeyError
                    # that would kill the probe task mid-run.
                    abstained = body.get("abstained")
                    citations = len(body.get("citations") or [])
            except httpx.HTTPError as exc:
                error = type(exc).__name__
            self.records.append(
                {
                    **_probe_record("query", started, status, error),
                    "abstained": abstained,
                    "citations": citations,
                }
            )
            await _wait_or_stop(self._stop, self._interval)

    def stop(self) -> None:
        self._stop.set()


async def main() -> None:
    args = parse_args()
    if not args.manifest.exists():
        sys.exit(f"error: {args.manifest} not found — run scripts/download_edgar.py first")
    manifest = parse_manifest(json.loads(args.manifest.read_text(encoding="utf-8")))
    entries = sorted(manifest.values(), key=lambda e: e.accession)
    corpus_dir = args.manifest.parent
    headers = {"Authorization": f"Bearer {mint_token(args.persona)}"}
    print(f"ingesting {len(entries)} filings as {args.persona} via {args.api}")

    results: dict[str, dict[str, Any]] = {}
    upload_sem = asyncio.Semaphore(args.upload_concurrency)
    probe_client = httpx.AsyncClient(base_url=args.api, timeout=10.0)
    probe = Probe(probe_client, headers, args.probe_interval)
    query_probe = QueryProbe(
        probe_client,
        headers,
        args.probe_question,
        args.max_query_latency_ms,
        args.query_probe_interval,
    )

    async with httpx.AsyncClient(base_url=args.api, timeout=120.0) as client:
        probe_task = asyncio.create_task(probe.run())
        query_probe_task = asyncio.create_task(query_probe.run())
        started = time.monotonic()
        started_at = datetime.now(UTC)

        async def upload(entry: ManifestEntry) -> None:
            async with upload_sem:
                content = (corpus_dir / entry.filename).read_bytes()
                record: dict[str, Any] = {
                    "accession": entry.accession,
                    "ticker": entry.ticker,
                    "form": entry.form,
                    "filed": entry.filed,
                    "sha256": entry.sha256,
                    "size_bytes": entry.size_bytes,
                }
                try:
                    upload_started = time.monotonic()
                    response = await client.post(
                        "/v1/documents",
                        headers=headers,
                        files={"file": (Path(entry.filename).name, content)},
                        data={"title": f"{entry.ticker} {entry.form} {entry.filed}"},
                    )
                    record["upload_ms"] = round((time.monotonic() - upload_started) * 1000, 1)
                    if response.status_code == 202:
                        body = response.json()
                        record.update(
                            document_id=body["document_id"],
                            job_id=body["job_id"],
                            status=body["status"],
                            # The status AT UPLOAD: "ready" means dedup reused an
                            # already-ingested document (no new ingestion work);
                            # "pending" means a genuinely new ingest job.
                            upload_status=body["status"],
                        )
                        probe.add_job(body["job_id"])
                    else:
                        record.update(status="upload_failed", error=f"HTTP {response.status_code}")
                except httpx.HTTPError as exc:
                    record.update(status="upload_failed", error=type(exc).__name__)
                results[entry.accession] = record

        await asyncio.gather(*(upload(entry) for entry in entries))
        uploads_done = time.monotonic()
        uploaded = sum(1 for r in results.values() if "job_id" in r)
        print(
            f"uploads done: {uploaded}/{len(entries)} accepted in "
            f"{uploads_done - started:.0f} s; waiting for jobs..."
        )

        pending = {r["job_id"]: r for r in results.values() if "job_id" in r}
        poll_sem = asyncio.Semaphore(args.upload_concurrency)
        deadline = time.monotonic() + args.job_timeout
        while pending and time.monotonic() < deadline:
            round_started = time.monotonic()

            async def poll(job_id: str) -> tuple[str, str | None, str | None]:
                async with poll_sem:
                    try:
                        response = await client.get(f"/v1/jobs/{job_id}", headers=headers)
                        if response.status_code == 200:
                            body = response.json()
                            return job_id, body["status"], body["error"]
                        return job_id, None, f"HTTP {response.status_code}"
                    except httpx.HTTPError as exc:
                        return job_id, None, type(exc).__name__

            for job_id, status, error in await asyncio.gather(
                *(poll(job_id) for job_id in list(pending))
            ):
                record = pending[job_id]
                if status in TERMINAL:
                    record["status"] = status
                    record["error"] = error
                    del pending[job_id]
            if pending:
                ready = sum(1 for r in results.values() if r.get("status") == "ready")
                failed = sum(1 for r in results.values() if r.get("status") == "failed")
                print(
                    f"  jobs: {ready} ready, {failed} failed, {len(pending)} in flight "
                    f"({time.monotonic() - started:.0f} s elapsed)",
                    flush=True,
                )
                await asyncio.sleep(max(0.0, 2.0 - (time.monotonic() - round_started)))

        for job_id, record in pending.items():
            record["status"] = "timeout"
            record["error"] = f"job {job_id} not terminal within {args.job_timeout} s"
        probe.stop()
        query_probe.stop()
        await probe_task
        await query_probe_task
        finished = time.monotonic()
    await probe_client.aclose()

    counts: dict[str, int] = {}
    for record in results.values():
        counts[record["status"]] = counts.get(record["status"], 0) + 1
    probe_records = probe.records + query_probe.records
    stats = probe_stats(
        probe_records, args.max_probe_latency_ms, query_max_latency_ms=args.max_query_latency_ms
    )
    outcomes = query_outcomes(query_probe.records)
    upload_latencies = [
        r["upload_ms"] for r in results.values() if "job_id" in r and "upload_ms" in r
    ]
    report = {
        "api": args.api,
        "persona": args.persona,
        "started_at": started_at.isoformat(),
        "documents_total": len(entries),
        "status_counts": counts,
        "wall_clock_s": round(finished - started, 1),
        "upload_phase_s": round(uploads_done - started, 1),
        "upload": latency_summary(upload_latencies),
        "probe": stats,
        "probe_question": args.probe_question,
        "query_outcomes": outcomes,
        "blocked_records": blocked_records(
            probe_records, args.max_probe_latency_ms, query_max_latency_ms=args.max_query_latency_ms
        ),
        "max_probe_latency_ms": args.max_probe_latency_ms,
        "max_query_latency_ms": args.max_query_latency_ms,
        "documents": [results[e.accession] for e in entries],
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(f"\nstatus counts: {counts}")
    print(f"wall clock: {finished - started:.0f} s (upload phase {uploads_done - started:.0f} s)")
    for endpoint, endpoint_stats in stats["by_endpoint"].items():
        print(
            f"probe {endpoint}: n={endpoint_stats['count']} blocked={endpoint_stats['blocked']} "
            f"p50={endpoint_stats['p50_ms']} ms p95={endpoint_stats['p95_ms']} ms "
            f"max={endpoint_stats['max_ms']} ms"
        )
    print(f"query outcomes: {outcomes}")
    upload_summary = report["upload"]
    print(
        f"upload latency (accepted): n={upload_summary['count']} "
        f"p50={upload_summary['p50_ms']} ms p95={upload_summary['p95_ms']} ms "
        f"max={upload_summary['max_ms']} ms"
    )
    print(f"report: {args.report}")
    failures = [r for r in results.values() if r["status"] != "ready"]
    for record in failures[:10]:
        print(f"  NOT READY: {record['accession']} -> {record['status']}: {record.get('error')}")
    if failures or stats["blocked_total"]:
        sys.exit(
            f"error: {len(failures)} documents not ready, "
            f"{stats['blocked_total']} blocked probe requests"
        )
    print(
        f"\nOK — all {len(entries)} documents ready; API never blocked during ingestion "
        f"(healthz/list/jobs AND the query path)"
    )


if __name__ == "__main__":
    asyncio.run(main())
