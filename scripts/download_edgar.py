"""Acquire 300+ real public SEC EDGAR filings for the bulk-ingestion claim.

Etiquette (SEC fair-access guidance): a descriptive User-Agent identifying
the project and contact — plain "Name email@domain" shape, which SEC's edge
accepts (versioned/parenthesized UAs and noreply domains get 403) — and a
conservative request-rate cap well under the 10 requests/s ceiling
(default 4/s, refused above 10). Downloads are
resumable: data/edgar/manifest.json records every acquired filing with its
SHA-256, and a re-run skips files whose bytes still match the manifest.

The corpus lands in data/edgar/ (git-ignored — hundreds of MB); the manifest
is what ticket 11 freezes (ids + content hashes). Usage:

    uv run python scripts/download_edgar.py                 # 320 filings
    uv run python scripts/download_edgar.py --target 350 --rate 2
    uv run python scripts/download_edgar.py --contact you@example.com
"""

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from app.edgar import (
    DEFAULT_CONTACT,
    DEFAULT_REQUESTS_PER_S,
    DEFAULT_TICKERS,
    SUBMISSIONS_URL,
    TICKERS_URL,
    ManifestEntry,
    RateLimiter,
    build_user_agent,
    interleave_filings,
    needs_download,
    parse_manifest,
    select_filings,
    ticker_cik_map,
)

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=int, default=320, help="total filings to acquire")
    parser.add_argument("--per-company", type=int, default=8, help="max 10-Ks per company")
    parser.add_argument("--out", type=Path, default=Path("data/edgar"), help="corpus directory")
    parser.add_argument(
        "--rate", type=float, default=DEFAULT_REQUESTS_PER_S, help="requests/s (SEC cap: 10)"
    )
    parser.add_argument(
        "--contact",
        default=os.environ.get("EDGAR_CONTACT", DEFAULT_CONTACT),
        help="contact for the User-Agent (or EDGAR_CONTACT env)",
    )
    return parser.parse_args()


def fetch_json(client: httpx.Client, url: str, limiter: RateLimiter) -> dict[str, Any]:
    for attempt in range(4):
        limiter.acquire()
        response = client.get(url)
        if response.status_code == 200:
            return response.json()
        if response.status_code in RETRYABLE_STATUS:
            time.sleep(2.0**attempt)
            continue
        if response.status_code == 403:
            sys.exit(f"error: 403 from {url} — SEC blocked the client; check User-Agent/rate")
        sys.exit(f"error: GET {url} -> {response.status_code}")
    sys.exit(f"error: GET {url} still failing after 4 attempts")


def download_filing(
    client: httpx.Client, url: str, destination: Path, limiter: RateLimiter
) -> tuple[str, int]:
    """Stream to a temp file, hash while writing, rename only when complete —
    an interrupted run never leaves a half-written filing that looks done."""
    for attempt in range(4):
        limiter.acquire()
        digest = hashlib.sha256()
        size = 0
        temp = destination.with_suffix(destination.suffix + ".part")
        try:
            with client.stream("GET", url) as response:
                if response.status_code in RETRYABLE_STATUS:
                    response.read()
                    time.sleep(2.0**attempt)
                    continue
                if response.status_code != 200:
                    sys.exit(f"error: GET {url} -> {response.status_code}")
                with temp.open("wb") as handle:
                    for chunk in response.iter_bytes():
                        digest.update(chunk)
                        size += len(chunk)
                        handle.write(chunk)
        except httpx.TransportError:
            temp.unlink(missing_ok=True)
            if attempt == 3:
                raise
            time.sleep(2.0**attempt)
            continue
        temp.replace(destination)
        return digest.hexdigest(), size
    sys.exit(f"error: GET {url} still failing after 4 attempts")


def file_sha256(path: Path) -> str | None:
    if not path.exists():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    args = parse_args()
    if args.target < 1 or args.per_company < 1:
        sys.exit("error: --target and --per-company must be >= 1")
    filings_dir = args.out / "filings"
    filings_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = args.out / "manifest.json"
    manifest: dict[str, ManifestEntry] = {}
    if manifest_path.exists():
        manifest = parse_manifest(json.loads(manifest_path.read_text(encoding="utf-8")))

    limiter = RateLimiter(args.rate)
    started = time.monotonic()
    headers = {"User-Agent": build_user_agent(args.contact), "Accept-Encoding": "gzip, deflate"}
    with httpx.Client(headers=headers, timeout=60.0, follow_redirects=True) as client:
        print(f"User-Agent: {headers['User-Agent']}")
        print(f"rate cap: {args.rate} requests/s (SEC ceiling 10)")

        # Resume: verify every manifest entry against the bytes on disk.
        complete: set[str] = set()
        for accession, entry in manifest.items():
            if not needs_download(entry, file_sha256(args.out / entry.filename)):
                complete.add(accession)
        print(f"manifest: {len(manifest)} entries, {len(complete)} verified on disk")
        if len(complete) >= args.target:
            print(f"OK — target {args.target} already acquired; nothing to do")
            return

        tickers = ticker_cik_map(fetch_json(client, TICKERS_URL, limiter))
        by_company = []
        ticker_by_cik: dict[int, str] = {}
        for ticker in DEFAULT_TICKERS:
            cik = tickers.get(ticker)
            if cik is None:
                print(f"warning: ticker {ticker} not in SEC ticker map; skipping")
                continue
            submissions = fetch_json(client, SUBMISSIONS_URL.format(cik=cik), limiter)
            by_company.append(select_filings(submissions, limit=args.per_company))
            ticker_by_cik[cik] = ticker
        candidates = interleave_filings(by_company)
        print(f"candidates: {len(candidates)} filings across {len(by_company)} companies")

        downloaded = 0
        for filing in candidates:
            if len(complete) >= args.target:
                break
            if filing.accession in complete:
                continue
            filename = f"filings/{filing.accession}-{filing.primary_document}"
            destination = args.out / filename
            destination.parent.mkdir(parents=True, exist_ok=True)
            sha256, size = download_filing(client, filing.url, destination, limiter)
            manifest[filing.accession] = ManifestEntry(
                ticker=ticker_by_cik[filing.cik],
                cik=filing.cik,
                accession=filing.accession,
                form=filing.form,
                filed=filing.filed,
                url=filing.url,
                filename=filename,
                sha256=sha256,
                size_bytes=size,
            )
            complete.add(filing.accession)
            downloaded += 1
            # Persist after every file: an interrupted run resumes exactly here.
            manifest_path.write_text(
                json.dumps({a: e.to_dict() for a, e in sorted(manifest.items())}, indent=2) + "\n",
                encoding="utf-8",
            )
            print(
                f"[{len(complete)}/{args.target}] {filing.accession} "
                f"({filing.form} {filing.filed}) {size / 1e6:.1f} MB"
            )

    elapsed = time.monotonic() - started
    total_bytes = sum(e.size_bytes for e in manifest.values())
    print(
        f"\nOK — {len(complete)} filings acquired ({downloaded} new this run), "
        f"{total_bytes / 1e6:.0f} MB total, {elapsed:.0f} s"
    )
    print(f"manifest: {manifest_path}")
    if len(complete) < args.target:
        sys.exit(f"error: only {len(complete)} filings available below target {args.target}")


if __name__ == "__main__":
    main()
