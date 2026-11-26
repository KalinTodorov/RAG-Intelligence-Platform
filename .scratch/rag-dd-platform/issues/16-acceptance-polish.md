# 16 — Acceptance and polish: the repo is interview-ready

Spec of record: `specs/rag-dd-platform-v1.md` (AC-1…AC-9, NFR-4, NFR-5, governing trade-off rule).

**What to build:** The definition of done is verified end-to-end and the repository presents itself. Coverage ratchets to the final 85% gate (configurable) and CI is green. Every acceptance criterion is re-verified with evidence: AC-1 bulk ingestion with the responsiveness probe RE-RUN through the query path during a 300+ document ingest (the probe ticket could only use list/jobs/healthz); AC-2 acl_leak_rate = 0 on the full eval run; AC-3 tenant isolation with RLS and with the SQL predicate alone; AC-4 live ACL effect; AC-5 verifier rejections; AC-6 comparable tagged Langfuse runs; AC-7 full compose stack (including Langfuse) with healthy readyz; AC-8 coverage gate; AC-9 JSON log hygiene. Latency targets (query p95, upload p95) are defined from the measured baseline, never assumed. The README carries the architecture diagram, the defended trade-offs and deliberate scope cuts (query rewrite, rate limiting), the demo transcript, eval results with Langfuse run links, and the judge–human agreement number. MIT license, non-root images confirmed.

**Blocked by:** 10 — EDGAR scale; 13 — LLM judge + calibration; 14 — Demo walkthrough; 15 — Reranker experiment.

**Status:** ready-for-agent

- [ ] Coverage gate at 85% (configurable), CI green end-to-end (AC-8)
- [ ] AC-1 re-verified: query-path responsiveness probe during 300+ document bulk ingestion
- [ ] AC-2…AC-7, AC-9 each re-verified with recorded evidence
- [ ] Query p95 and upload p95 latency targets defined from measured baseline (NFR-5)
- [ ] README: architecture diagram, trade-offs, defended scope cuts, demo transcript, eval results + run links, judge agreement
- [ ] Full compose stack (incl. Langfuse) starts with one command; readyz healthy (AC-7)
- [ ] Non-root containers, env-only secrets, pinned lockfile confirmed (NFR-2, NFR-3)
- [ ] Spec of record filable as a GitHub issue with ready-for-agent label once repo/gh exist (tracker fallback noted)