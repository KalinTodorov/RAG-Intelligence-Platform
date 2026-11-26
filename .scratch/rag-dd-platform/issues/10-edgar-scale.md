# 10 — EDGAR scale: 300+ documents, API never blocked

Spec of record: `specs/rag-dd-platform-v1.md` (AC-1, NFR-1, corpus decision).

**What to build:** A downloader script acquires 300+ real public filings from SEC EDGAR with proper etiquette: a descriptive User-Agent identifying the project and contact, and a conservative request-rate cap within SEC fair-access limits. MAX_UPLOAD_MB is sized so real 10-Ks (multi-MB HTML) pass validation. The bulk corpus ingests through the normal upload path with every job ending ready or failed, while the API stays responsive: a responsiveness probe exercises list, jobs, and healthz DURING ingestion and records latencies (the query path does not exist yet at this ticket's frontier position — the query-based probe re-run is an acceptance item in ticket 16, after grounded answers land). Local embedding time for the batch is measured and reported so the bulk claim is honest about wall-clock cost on this hardware.

**Blocked by:** 05 — Embed, persist, retry.

**Status:** ready-for-agent

- [ ] Downloader uses a descriptive User-Agent and a rate cap within SEC fair-access guidance; downloads are resumable/re-runnable
- [ ] MAX_UPLOAD_MB admits real 10-K files
- [ ] 300+ documents ingest via the normal upload path; every job ends ready or failed (AC-1)
- [ ] Responsiveness probe (list/jobs/healthz) during bulk ingestion shows no blocked requests; results recorded
- [ ] Wall-clock embedding/ingestion time for the batch measured and reported
- [ ] Corpus stored so the freeze ticket can manifest it (ids + content hashes)
- [ ] Coverage gate ratcheted per the plan