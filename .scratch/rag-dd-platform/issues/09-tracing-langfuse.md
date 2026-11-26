# 09 — Tracing: every request and job visible in Langfuse

Spec of record: `specs/rag-dd-platform-v1.md` (FR-17, FR-18, AC-9, Langfuse topology decision).

**What to build:** The self-hosted Langfuse v3 stack joins compose: web, worker, ClickHouse, and a dedicated Langfuse Postgres, reusing the app's Redis and MinIO under separate namespaces; Langfuse state stays out of the app database. Before wiring, check the current Langfuse self-hosting docs and measure the stack's idle footprint next to Ollama on this machine (32 GB RAM, 8 GB VRAM). Every query gets a trace with spans auth, retrieve_dense, retrieve_keyword, fuse, rerank (when enabled), generate, verify; every ingestion job gets parse, chunk, embed, upsert spans. Each request and job carries a trace_id surfaced in the API response. structlog lines carry request_id, tenant_id, trace_id (plus document_id/job_id where relevant) and NEVER document text or raw prompts — enforced by a test. Langfuse stays out of CI entirely.

**Blocked by:** 07 — Grounded answers.

**Status:** done (2026-11-26)

- [x] Langfuse v3 stack runs in compose (web, worker, clickhouse, dedicated postgres; shared Redis/MinIO namespaced); current self-hosting docs checked and footprint noted
- [x] A query produces one trace with all FR-17 spans; an ingestion job produces parse/chunk/embed/upsert spans
- [x] trace_id returned in the query response matches the Langfuse trace
- [x] Log hygiene test: every line JSON with request_id/tenant_id/trace_id; no document text or raw prompts anywhere in logs (AC-9)
- [x] Langfuse absent from CI; app tests unaffected when Langfuse is down
- [x] Coverage gate ratcheted per the plan

## Completion notes

- Docs checked 2026-11-26: langfuse.com self-hosting now defaults to **v4**; the spec locks
  v3, so images pin the last v3 release **3.227.1** (web + worker), ClickHouse 26.3.62.3,
  dedicated Postgres 17.12-alpine. `REDIS_CONNECTION_STRING` verified in the 3.227.1 source
  (ioredis parses the db index) → shared app Redis under **db 1**; shared SeaweedFS under
  bucket `langfuse` (one-shot `langfuse-s3-init` reuses the app image's `ensure_bucket`).
  Headless `LANGFUSE_INIT_*` provisions org/project/API keys + demo login. Both Langfuse
  servers need `HOSTNAME=0.0.0.0` (Docker's container-id HOSTNAME otherwise binds them to
  eth0 only, breaking loopback healthchecks).
- Idle footprint measured next to loaded Ollama (README "Tracing"): Langfuse ≈ 2.4 GiB
  (web 940 MiB, ClickHouse 900 MiB, worker 460 MiB, postgres 95 MiB); whole stack ≈ 8.8 GiB
  in the 15.5 GiB WSL2 VM on the 32 GB host.
- SDK: `langfuse>=3,<4` (3.15.0 locked). trace_id = request_id = uuid4().hex (the SDK's
  32-hex format); query spans auth/embed_query/retrieve_dense/retrieve_keyword/fuse/
  rerank(when enabled)/generate/verify; ingest attempt spans fetch/parse/chunk/embed/upsert.
  Job rows persist the latest attempt's trace_id (migration 0002), surfaced by GET /v1/jobs.
- Tests: `tests/test_tracing.py` at seams 1+2 with an injected RecordingTracer (same
  override seam as the provider fakes); AC-9 hygiene test over the real upload→ingest→
  answered+abstained query path; real-SDK resilience test against an unreachable host.
  CI unchanged — no Langfuse server, no containers, no GPU.
- Live proof: `scripts/verify_tracing.py` uploaded a memo, the real Ollama worker ingested
  it, the real 7B answered, and BOTH returned trace ids resolved via the Langfuse API to
  traces carrying every required span (run 2026-11-26, all green).
- Full suite: 285 passed, coverage 98.46% (gate stays 80 per the README ratchet plan).
- Two-axis review (Standards + Spec) run on the diff; fixes landed: abstain helper extracted
  (was a 3× duplicated shape), unused `input=` kwarg dropped from the span facade, and the
  auth-ordering deviation pinned by a test: auth now runs inside the handler (for the FR-17
  auth span), so FastAPI body validation precedes it — invalid body + no token is 422, not
  401. Deliberate: the request schema is public via /docs, so nothing new is revealed.
  Accepted judgement calls: answer text goes to the Langfuse trace (access-controlled store;
  AC-9 governs logs, which stay text-free), extra embed_query/fetch spans mirror real steps,
  one trace per attempt (job row keeps the latest attempt's id).