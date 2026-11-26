# 05 — Embed, persist, retry: a PDF becomes authorized, embedded chunks

Spec of record: `specs/rag-dd-platform-v1.md` (FR-9, FR-10, FR-11, amendments 2/5, ingestion flow steps 6–8).

**What to build:** The stub pipeline from the upload tracer becomes real. A worker job parses and chunks (plugging in the pure functions), embeds in batches via the Ollama embedder with bounded concurrency (semaphore, EMBED_BATCH_SIZE), and upserts all chunks in ONE transaction on the (document_id, ordinal) key, copying tenant_id, visibility, and allowed_principals from the document onto every chunk, then sets the document ready. Embedding prefixes: verify against the nomic-embed-text model card whether task prefixes (search_document: / search_query:) are required and encode them in the embedder — a prefix mismatch silently lowers hit rate. A deterministic fake embedder exists for tests/CI. Transient failures retry with exponential backoff up to INGEST_MAX_ATTEMPTS; permanent failure marks the document failed with an error message and retains the job. Re-running a job replaces the document's chunks atomically and idempotently — no duplicates, no half-written state.

**Blocked by:** 03 — Upload tracer; 04 — Parsers and chunker.

**Status:** done (2026-11-26)

- [x] Real filing fixture uploads and reaches ready with chunks carrying embeddings and copied ACL fields (tenant, visibility, allowed_principals)
- [x] Nomic task-prefix requirement verified against the model card and encoded in the embedder (document and query sides)
- [x] Deterministic fake embedder produces stable vectors offline; worker tests use it
- [x] Upsert is one transaction on the (document_id, ordinal) key; re-running a job replaces chunks atomically with no duplicates (worker-seam test)
- [x] Transient failures retry with exponential backoff up to INGEST_MAX_ATTEMPTS; permanent failure marks document failed with error, job retained (worker-seam test)
- [x] Embedding calls bounded by semaphore; INGEST_CONCURRENCY jobs run concurrently
- [x] Coverage gate ratcheted per the plan

Close notes: 161 tests pass, coverage 98.11% (gate 72). Commit 7a1b28e on main. Both review
axes run; fixes landed for the retry-guard gap (job-ready marking moved inside the protected
try so a DB blip retries instead of stranding the job in processing), owner-role test reads
converted to app-role tenant_session reads (RLS-scoped, per the seam rule), the max_jobs
wiring assertion replaced with a real-queue concurrency behavior test, and the upsert's
duplicate column list derived from the row keys. Prefix verification: the Ollama library page
is silent, but the upstream model card (nomic-ai/nomic-embed-text-v1.5) states prefixes are
required — `search_document: ` / `search_query: ` are applied inside both embedder
implementations; wire-payload tests assert the literals independently of the constants.
Real fixture: Apple FY2024 10-K (public domain, 1.5 MB inline-XBRL HTML) committed under
tests/fixtures/filings/; parses to 2435 blocks → 80 chunks (0 headings — Apple uses styled
divs, the documented EDGAR heuristic limit from ticket 04). Deliberate choices: document
ready commits in the same transaction as the chunk upsert (no chunks-but-processing window);
the worker's final _set_state("ready") re-writes ready harmlessly so stub-pipeline tests keep
working; failure messages are sanitized (known-safe error types pass through, anything else
stores only the exception class name — a DB error's str can carry chunk text); the embed
semaphore lives in worker ctx, shared across all concurrent jobs; permanent failures (parse
errors, NoSuchKey, missing storage_key) fail fast at attempt 1. Worker now waits for
ollama-init in compose. Frontier: ticket 06 (retrieval ACL + RRF).