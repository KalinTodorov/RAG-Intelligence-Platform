# 09 — Tracing: every request and job visible in Langfuse

Spec of record: `specs/rag-dd-platform-v1.md` (FR-17, FR-18, AC-9, Langfuse topology decision).

**What to build:** The self-hosted Langfuse v3 stack joins compose: web, worker, ClickHouse, and a dedicated Langfuse Postgres, reusing the app's Redis and MinIO under separate namespaces; Langfuse state stays out of the app database. Before wiring, check the current Langfuse self-hosting docs and measure the stack's idle footprint next to Ollama on this machine (32 GB RAM, 8 GB VRAM). Every query gets a trace with spans auth, retrieve_dense, retrieve_keyword, fuse, rerank (when enabled), generate, verify; every ingestion job gets parse, chunk, embed, upsert spans. Each request and job carries a trace_id surfaced in the API response. structlog lines carry request_id, tenant_id, trace_id (plus document_id/job_id where relevant) and NEVER document text or raw prompts — enforced by a test. Langfuse stays out of CI entirely.

**Blocked by:** 07 — Grounded answers.

**Status:** ready-for-agent

- [ ] Langfuse v3 stack runs in compose (web, worker, clickhouse, dedicated postgres; shared Redis/MinIO namespaced); current self-hosting docs checked and footprint noted
- [ ] A query produces one trace with all FR-17 spans; an ingestion job produces parse/chunk/embed/upsert spans
- [ ] trace_id returned in the query response matches the Langfuse trace
- [ ] Log hygiene test: every line JSON with request_id/tenant_id/trace_id; no document text or raw prompts anywhere in logs (AC-9)
- [ ] Langfuse absent from CI; app tests unaffected when Langfuse is down
- [ ] Coverage gate ratcheted per the plan