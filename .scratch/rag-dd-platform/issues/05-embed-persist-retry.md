# 05 — Embed, persist, retry: a PDF becomes authorized, embedded chunks

Spec of record: `specs/rag-dd-platform-v1.md` (FR-9, FR-10, FR-11, amendments 2/5, ingestion flow steps 6–8).

**What to build:** The stub pipeline from the upload tracer becomes real. A worker job parses and chunks (plugging in the pure functions), embeds in batches via the Ollama embedder with bounded concurrency (semaphore, EMBED_BATCH_SIZE), and upserts all chunks in ONE transaction on the (document_id, ordinal) key, copying tenant_id, visibility, and allowed_principals from the document onto every chunk, then sets the document ready. Embedding prefixes: verify against the nomic-embed-text model card whether task prefixes (search_document: / search_query:) are required and encode them in the embedder — a prefix mismatch silently lowers hit rate. A deterministic fake embedder exists for tests/CI. Transient failures retry with exponential backoff up to INGEST_MAX_ATTEMPTS; permanent failure marks the document failed with an error message and retains the job. Re-running a job replaces the document's chunks atomically and idempotently — no duplicates, no half-written state.

**Blocked by:** 03 — Upload tracer; 04 — Parsers and chunker.

**Status:** ready-for-agent

- [ ] Real filing fixture uploads and reaches ready with chunks carrying embeddings and copied ACL fields (tenant, visibility, allowed_principals)
- [ ] Nomic task-prefix requirement verified against the model card and encoded in the embedder (document and query sides)
- [ ] Deterministic fake embedder produces stable vectors offline; worker tests use it
- [ ] Upsert is one transaction on the (document_id, ordinal) key; re-running a job replaces chunks atomically with no duplicates (worker-seam test)
- [ ] Transient failures retry with exponential backoff up to INGEST_MAX_ATTEMPTS; permanent failure marks document failed with error, job retained (worker-seam test)
- [ ] Embedding calls bounded by semaphore; INGEST_CONCURRENCY jobs run concurrently
- [ ] Coverage gate ratcheted per the plan