# 10 — EDGAR scale: 300+ documents, API never blocked

Spec of record: `specs/rag-dd-platform-v1.md` (AC-1, NFR-1, corpus decision).

**What to build:** A downloader script acquires 300+ real public filings from SEC EDGAR with proper etiquette: a descriptive User-Agent identifying the project and contact, and a conservative request-rate cap within SEC fair-access limits. MAX_UPLOAD_MB is sized so real 10-Ks (multi-MB HTML) pass validation. The bulk corpus ingests through the normal upload path with every job ending ready or failed, while the API stays responsive: a responsiveness probe exercises list, jobs, and healthz DURING ingestion and records latencies (the query path does not exist yet at this ticket's frontier position — the query-based probe re-run is an acceptance item in ticket 16, after grounded answers land). Local embedding time for the batch is measured and reported so the bulk claim is honest about wall-clock cost on this hardware.

**Blocked by:** 05 — Embed, persist, retry.

**Status:** done

- [x] Downloader uses a descriptive User-Agent and a rate cap within SEC fair-access guidance; downloads are resumable/re-runnable
- [x] MAX_UPLOAD_MB admits real 10-K files
- [x] 300+ documents ingest via the normal upload path; every job ends ready or failed (AC-1)
- [x] Responsiveness probe (list/jobs/healthz) during bulk ingestion shows no blocked requests; results recorded
- [x] Wall-clock embedding/ingestion time for the batch measured and reported
- [x] Corpus stored so the freeze ticket can manifest it (ids + content hashes)
- [x] Coverage gate ratcheted per the plan

## Evidence (2026-11-26, live on the dev laptop)

- `scripts/download_edgar.py`: UA `RAG DD Platform Research admin@rag-dd-platform.local`
  (plain `Name email@domain` shape — SEC's Akamai edge 403s versioned/parenthesized UAs and
  noreply.github.com addresses; verified live), 4 req/s cap (SEC ceiling 10, refused above).
  320 10-Ks / 147 companies / 1.42 GB in 122 s; re-run verified all 320 SHA-256s, 0 re-downloads.
- `MAX_UPLOAD_MB` default 25 → 50 (config, compose, .env.example); corpus largest 18.3 MB.
  API test uploads the real 1.5 MB AAPL 10-K fixture through the default cap.
- `scripts/bulk_ingest.py`: **320/320 ready, 0 failed**; wall clock 2698 s (uploads 61 s).
  Embedding measured directly from the 320 Langfuse traces' embed spans: 8852 s total
  (147.5 min), mean 27.7 s/document — 3.28x wall clock at INGEST_CONCURRENCY=4.
  Probe: 10,322 requests, **0 blocked** — healthz p95 109 ms, list p95 297 ms, jobs p95 219 ms;
  max < 1 s. Report: `data/edgar/bulk-ingest-report.json` (document_id + sha256 per filing —
  the freeze ticket's input); manifest: `data/edgar/manifest.json` (both git-ignored under
  `data/edgar/`, reproducible via the scripts).
- Coverage gate 80 → 82; full suite 311 passed, total coverage 98.55% (`app/edgar.py` 100%).