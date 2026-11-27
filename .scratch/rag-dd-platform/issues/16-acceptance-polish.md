# 16 — Acceptance and polish: the repo is interview-ready

Spec of record: `specs/rag-dd-platform-v1.md` (AC-1…AC-9, NFR-4, NFR-5, governing trade-off rule).

**What to build:** The definition of done is verified end-to-end and the repository presents itself. Coverage ratchets to the final 85% gate (configurable) and CI is green. Every acceptance criterion is re-verified with evidence: AC-1 bulk ingestion with the responsiveness probe RE-RUN through the query path during a 300+ document ingest (the probe ticket could only use list/jobs/healthz); AC-2 acl_leak_rate = 0 on the full eval run; AC-3 tenant isolation with RLS and with the SQL predicate alone; AC-4 live ACL effect; AC-5 verifier rejections; AC-6 comparable tagged Langfuse runs; AC-7 full compose stack (including Langfuse) with healthy readyz; AC-8 coverage gate; AC-9 JSON log hygiene. Latency targets (query p95, upload p95) are defined from the measured baseline, never assumed. The README carries the architecture diagram, the defended trade-offs and deliberate scope cuts (query rewrite, rate limiting), the demo transcript, eval results with Langfuse run links, and the judge–human agreement number. MIT license, non-root images confirmed.

**Blocked by:** 10 — EDGAR scale; 13 — LLM judge + calibration; 14 — Demo walkthrough; 15 — Reranker experiment.

**Status:** done (2026-11-27) — evidence map: [`ACCEPTANCE.md`](../../../ACCEPTANCE.md)

- [x] Coverage gate at 85% (configurable), CI green end-to-end (AC-8) — gate in
      pyproject; full suite 476 passed / 97.49% at 17d90a1f; mypy + ruff green;
      remote CI green at 2a4b706 (all 4 jobs success, Actions run 46077342666)
- [x] AC-1 re-verified: query-path responsiveness probe during 300+ document
      bulk ingestion — disposable isolated stack (docker-compose.ac1.yml),
      320/320 ready, 12,566 cheap probes 0 blocked, 278 query probes (275 cited
      answers, p95 11.4 s ≈ idle 12.48 s); 4 cold-start per-request deviations
      documented with server-side request ids (incl. one 503) — not an
      unqualified "0 blocked" claim; evidence: eval/ac1-bulk-ingest-report.json
- [x] AC-2…AC-7, AC-9 each re-verified with recorded evidence — acceptance run
      eval-v1-17d90a1f-bd56144f-20261127T221250Z PASS (leak 0.0, all floors),
      recording verified in ClickHouse; demo re-run PASS; one-command stack
      restart + readyz; verify_tracing OK; suite covers AC-3/5/9
- [x] Query p95 and upload p95 latency targets defined from measured baseline
      (NFR-5) — query p95 ≤ 15 s (idle 12.48 s / under-load 11.41 s), upload
      p95 ≤ 3 s (measured 2.45 s); README "Latency targets (NFR-5)"
- [x] README: architecture diagram, trade-offs, defended scope cuts, demo
      transcript, eval results + run links, judge agreement (0.839)
- [x] Full compose stack (incl. Langfuse) starts with one command; readyz
      healthy (AC-7) — down + up --build -d re-verified 2026-11-27
- [x] Non-root containers, env-only secrets, pinned lockfile confirmed
      (NFR-2, NFR-3) — docker inspect on every container; git check-ignore;
      uv sync --frozen in CI + Dockerfile
- [x] Spec of record filable as a GitHub issue with ready-for-agent label once
      repo/gh exist (tracker fallback noted) — publication note updated: repo
      exists, gh/token absent, committed markdown is the durable record