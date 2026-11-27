# Spec: RAG Intelligence Platform — Due-Diligence Assistant

SPEC_ID: rag-dd-platform
VERSION: 1.3 (v1.2 plus ticket-02 RLS refinement: NULLIF-wrapped tenant setting)
STATUS: ready-for-agent
DATE: 2026-11-26
LANGUAGE: Python 3.12

> Publication note: no issue tracker was configured at authoring time (no git repo, no gh CLI).
> This file is the spec of record. Update (2026-11-27, ticket 16): the public repository now
> exists — https://github.com/KalinTodorov/RAG-Intelligence-Platform — but the gh CLI is still
> absent and no issue-filing token is configured, so filing this spec as a GitHub issue with the
> `ready-for-agent` label remains pending; the committed markdown is the durable, reviewable
> fallback (the 16-ticket board lives under `.scratch/rag-dd-platform/issues/`).

> Amendment (2026-11-26, ticket 01, user-approved): MinIO withdrew its public Docker images
> (Docker Hub repos deleted; quay.io pulls return 401). The object store is now SeaweedFS
> (`chrislusf/seaweedfs`, S3 API via `weed server -s3`). The application contract is unchanged:
> S3 via aioboto3, provider-neutral `S3_*` environment variables, bucket ensured at app startup.

> Refinement (2026-11-26, ticket 02, found by the mandated first test): after a
> transaction-local `set_config` reverts, Postgres keeps a defined placeholder for the custom
> GUC, so `current_setting('app.tenant_id', true)` reads `''` (not NULL) on a reused pooled
> connection. The RLS policy expression is therefore
> `NULLIF(current_setting('app.tenant_id', true), '')::uuid` — a bare `::uuid` cast would
> error on `''` instead of failing closed. All other amendment-1 properties are unchanged.

## Problem Statement

Investment teams performing due diligence must answer questions over large sets of company
documents — filings, decks, contracts, data-room files — under two hard constraints: every answer
must be grounded in the actual documents with verifiable citations, and no answer may ever use a
document the asker is not allowed to see. Several firms (tenants) share one deployment, and within
a firm some files are restricted to named people or groups. Today this means manual reading,
ungrounded LLM answers that hallucinate, or search tools that leak restricted content across
permission boundaries. A wrong or leaked answer in an investment context is a fiduciary and
legal failure, not a UX inconvenience.

Secondary problem (project context): this repository is a portfolio showcase. A reviewer or
interviewer must be able to run the whole platform locally, for free, and *see* the security and
grounding guarantees demonstrated — not just read claims about them.

## Solution

A multi-tenant RAG backend where access control is enforced inside the retrieval SQL itself,
answers are generated only from authorized numbered chunks, and every citation is verified before
the response leaves the API. Ingestion is asynchronous so bulk uploads never block queries.
Hybrid retrieval (dense vectors + keyword) handles the exact tokens financial documents are full
of — tickers, amounts, section numbers. When the authorized sources do not cover a question, the
system abstains instead of guessing. Every request and job is traced, and a repeatable evaluation
harness measures retrieval quality, faithfulness, citation accuracy, abstention correctness, and
ACL leakage (which must be zero) across tagged, comparable runs.

The entire stack runs locally at near-zero cost: local models via Ollama on the developer's GPU,
self-hosted observability, committed fixture documents for an instant offline demo, and a scripted
walkthrough that performs the security story end-to-end in one command.

## User Stories

### Analyst (tenant member)

1. As an investment analyst, I want to ask natural-language due-diligence questions over my firm's documents, so that I can find answers in seconds instead of reading hundreds of pages.
2. As an investment analyst, I want every answer to carry citations with document title and page range, so that I can verify each claim against the source before relying on it.
3. As an investment analyst, I want each claim in an answer to carry a short verbatim quote from the cited chunk, so that I can spot-check grounding without opening the document.
4. As an investment analyst, I want the system to abstain with a short explanation when my authorized documents do not cover the question, so that I never mistake a guess for a grounded answer.
5. As an investment analyst, I want searches to match exact tickers, dollar amounts, and section numbers, so that keyword-precise questions are not lost by semantic-only retrieval.
6. As an investment analyst, I want to optionally scope a query to specific document ids, so that I can interrogate a single filing or a chosen subset of the data room.
7. As an investment analyst, I want a trace id on every response, so that I can point engineering at the exact request when an answer looks wrong.
8. As an investment analyst, I want queries to keep working while hundreds of documents are being ingested, so that bulk data-room uploads never interrupt my research.

### Restricted-document insider / outsider

9. As a restricted-document insider (a named user or group member), I want restricted files to be retrievable and citable for me exactly like normal files, so that authorization is invisible when I am authorized.
10. As a restricted-document outsider, I want restricted files to be invisible to my searches — never retrieved, never cited, never paraphrased — so that confidential material cannot leak to me through an answer.
11. As a restricted-document outsider, I want a question whose answer exists only in a restricted file to produce an abstention, so that the system's silence does not confirm or deny the document's contents.
12. As a restricted-document outsider, I want ACL changes to take effect on my very next query without re-ingestion, so that revoked access cannot linger in stale indexes.

### Firm admin

13. As a firm admin, I want to upload documents with a visibility setting (tenant-wide or restricted) and an allowed-principals list, so that I control who can see each file at ingestion time.
14. As a firm admin, I want to change a document's visibility and allowed principals via an admin-only endpoint, so that I can grant or revoke access as deal teams change.
15. As a firm admin, I want ACL updates to apply atomically to the document and all its chunks in one transaction, so that there is no window where some chunks carry stale permissions.
16. As a firm admin, I want non-admin members to be forbidden from changing ACLs, so that permission management stays with authorized roles.
17. As a firm admin, I want to poll a job's status (pending, processing, ready, failed) with attempts and error message, so that I can track ingestion of my uploads and diagnose failures.
18. As a firm admin, I want re-uploading identical content to reuse the existing document (per-tenant SHA-256 dedup), so that duplicate uploads do not pollute the corpus or waste embedding work.
19. As a firm admin, I want uploads to return immediately with a job id (202) rather than blocking on parsing, so that large files do not time out my client.
20. As a firm admin, I want unsupported file types rejected with 415 and oversized files with 413, so that I get clear, immediate feedback instead of silent failures.

### Tenant isolation

21. As a user of tenant B, I want to never retrieve or see any tenant A content, so that competing firms sharing the deployment cannot access each other's data rooms.
22. As a platform operator, I want row-level security as a database-enforced backstop keyed on a per-transaction tenant setting, so that tenant isolation survives even an application query that forgets its filter.
23. As a platform operator, I want the application to connect as a non-owner database role with forced RLS, so that the backstop cannot be silently bypassed by table ownership.
24. As a platform operator, I want an unset tenant setting to yield zero rows rather than an error or a full-table scan, so that a misconfigured session fails closed.

### Ingestion reliability

25. As a platform operator, I want ingestion jobs processed concurrently up to a configured limit with bounded embedding concurrency, so that bulk ingestion is fast without overwhelming the model server.
26. As a platform operator, I want transient ingestion failures retried with exponential backoff up to a configured attempt limit, so that flaky parses or embedder hiccups do not lose documents.
27. As a platform operator, I want permanently failed documents marked failed with an error message and the job retained for inspection, so that failures are visible and debuggable.
28. As a platform operator, I want re-running a job to replace a document's chunks atomically and idempotently, so that retries never produce duplicate or half-written chunks.
29. As a platform operator, I want raw files stored in an object store keyed by tenant and document id as the source of truth, so that documents can be re-ingested after parser or chunker improvements.
30. As a platform operator, I want every chunk to carry its document's tenant, visibility, and allowed principals plus page range and section title, so that the ACL filter needs no join and citations can point at pages.

### API consumer / developer

31. As an API consumer, I want every /v1 request authenticated by a Bearer JWT carrying sub, tenant_id, groups, and role, so that the caller's principal set is derived from verified claims.
32. As an API consumer, I want missing or invalid tokens rejected with 401, so that unauthenticated access is impossible.
33. As an API consumer, I want liveness and readiness endpoints where readiness checks database, Redis, and object store, so that orchestrators and I can distinguish "alive" from "able to serve".
34. As a developer, I want embeddings, LLM, and reranker each behind a swappable interface, so that providers can change without touching retrieval or generation logic.
35. As a developer, I want deterministic fake providers for tests and CI, so that the full test suite and eval smoke run free, fast, and offline without a GPU.
36. As a developer, I want configuration exclusively via environment variables with a pinned lockfile, so that deployments are reproducible and secrets never live in code.
37. As a developer, I want JSON structured logs with request_id, tenant_id, and trace_id and never document text or raw prompts, so that logs are safe to ship and aggregate.
38. As a developer, I want containers running as non-root with health checks, so that the deployment follows basic container hygiene.
39. As a developer, I want CI to fail below the configurable coverage threshold (target 85% line coverage), so that test discipline is enforced mechanically.

### Evaluation operator

40. As an eval operator, I want a dataset of answerable, unanswerable, and ACL-negative items with gold documents, gold passages, and a caller identity per item, so that every metric is measured against verified ground truth from the right principal's perspective.
41. As an eval operator, I want retrieval hit rate at k, faithfulness, citation accuracy, abstention correctness, and ACL leak rate computed per run, so that quality and security are both quantified.
42. As an eval operator, I want the ACL leak rate gated at exactly zero, so that any leak fails the run regardless of other scores.
43. As an eval operator, I want each run recorded as a Langfuse dataset run tagged with git SHA and a config hash (chunk size, embedding model, reranker, prompt version), so that any two runs are comparable and attributable.
44. As an eval operator, I want the faithfulness judge calibrated against a small human-labeled sample with judge–human agreement reported, so that LLM-as-judge noise is acknowledged and bounded rather than hidden.
45. As an eval operator, I want pass thresholds for quality metrics set after the first baseline run, so that targets are empirical rather than invented.
46. As an eval operator, I want LLM-assisted dataset expansion admitted only after programmatic verbatim verification of every gold passage against its document, so that generated items cannot poison the gold standard.

### Reviewer / interviewer (portfolio audience)

47. As a reviewer, I want one docker compose command to start the full stack (API, worker, Postgres+pgvector, Redis, S3 object store, Ollama, Langfuse) with models pulled automatically, so that I can run the platform without manual setup.
48. As a reviewer, I want committed fixture documents (real public filings plus synthetic restricted memos) and seeded tenants/personas, so that the demo works instantly and offline.
49. As a reviewer, I want a single demo script that prints a readable transcript — cited answer, outsider abstention, cross-tenant emptiness, live ACL grant — so that I can watch the security guarantees happen in one command.
50. As a reviewer, I want a token-minting CLI for the seeded personas (admin, member, insider, outsider, other-tenant user), so that I can reproduce any scenario manually in Swagger.
51. As a reviewer, I want a README with the architecture diagram, the reasoned trade-offs (including deliberate scope cuts), the demo transcript, and eval results with Langfuse run links, so that I can assess engineering judgment without running anything.
52. As a reviewer, I want an EDGAR downloader script that scales the corpus to 300+ documents, so that the bulk-ingestion acceptance claim is reproducible rather than asserted.
53. As a reviewer, I want the whole platform to run at near-zero cost on a single laptop (local models, self-hosted observability, no paid APIs), so that the demo is accessible to anyone.

## Implementation Decisions

### Governing trade-off rule

- Portfolio showcase: demonstrability wins over ops completeness when they conflict. Everything
  near-free; labor-intensive artifacts (eval items, calibration labels) are agent-drafted and
  user-approved.

### Providers and runtime (locked)

- Fully local model stack served by Ollama as a compose service with GPU reservation.
  - Generation: qwen2.5:7b-instruct (q4 quantization, fits 8 GB VRAM).
  - Embeddings: nomic-embed-text, 768 dimensions. EMBEDDING_DIM default is 768 (overrides the
    original spec's 1536); dimension is fixed per deployment — changing it requires re-embedding
    and migration, not a config flip.
  - Reranker: behind the Reranker interface, disabled by default; if enabled in the iterate
    phase, a small in-process ONNX cross-encoder.
- One HTTP client implements both Embedder and LLM interfaces against Ollama; models pulled via
  an init step in compose.
- Deterministic fake Embedder/LLM/Reranker implementations exist for unit tests, API tests, and
  CI eval smoke. CI never requires Ollama or a GPU.

### Stack (fixed by original spec)

- FastAPI + Uvicorn + Pydantic v2; SQLAlchemy 2 async + asyncpg; Alembic migrations.
- PostgreSQL 16 + pgvector >= 0.8; Redis 7 + ARQ; S3-compatible object store (SeaweedFS) via aioboto3.
- Parsers: pdfplumber (PDF), BeautifulSoup (HTML), python-docx (DOCX), plain text.
- Langfuse Python SDK + structlog; pytest, pytest-asyncio, pytest-cov, httpx, testcontainers,
  hypothesis; Docker + Docker Compose.
- Toolchain: uv (environment + lockfile), ruff (lint + format), mypy on application code,
  GitHub Actions CI on a public repo.

### Modules

- API service: routers, dependencies, JWT auth, principal resolver, schemas. Never does heavy
  work inline; uploads return 202 + job id.
- Ingestion worker: same image, different entrypoint; ARQ consumer; parsers, structure-first
  chunker, embedder client, atomic chunk upsert; bounded semaphore around embedding calls;
  concurrency up to INGEST_CONCURRENCY.
- Retrieval service: dense search, keyword search, ACL predicate builder, RRF fusion, optional
  rerank.
- Generation: prompt builder (numbered authorized chunks with title/page), LLM interface,
  structured-output validation, citation verifier, abstention logic.
- Providers: Ollama implementations + deterministic fakes behind Embedder/LLM/Reranker interfaces.
- Core: config (env-only), structlog setup, Langfuse tracing, security (JWT verification,
  principal building).
- DB: models, session management (per-transaction tenant setting), migrations.
- Eval harness: dataset items, runner, judges, calibration report.
- Tooling scripts: keypair setup, token minting, tenant/persona seeding, EDGAR downloader,
  demo walkthrough.

### Access control (five independent layers)

1. ACL predicate inside the WHERE clause of both dense and keyword SQL — filter before ranking;
   post-filtering alone is never acceptable. Predicate shape: tenant match AND (visibility =
   'tenant' OR allowed_principals overlaps the caller's principal array).
2. Postgres RLS as backstop, hardened per amendment: policy expression uses
   NULLIF(current_setting('app.tenant_id', true), '')::uuid (missing-ok; both NULL and the
   post-revert '' placeholder → zero rows, fail closed — see ticket-02 refinement);
   FORCE ROW LEVEL SECURITY on documents and chunks; policies include WITH CHECK; the app
   connects as a dedicated non-owner role; migrations run as the owner role; tenant setting is
   transaction-local.
3. ACL copied from document onto every chunk (tenant_id, visibility, allowed_principals) so the
   filter needs no join; ACL PATCH updates document and all chunks in one transaction and applies
   to the next query.
4. Prompt boundary: only authorized chunks enter the prompt.
5. Citation verifier rejects any chunk id outside the retrieved set.
- Cache keys (if any) include tenant id + hash of principal set. Logs store ids, never text.
- pgvector: HNSW index with hnsw.iterative_scan = strict_order so selective ACL filters do not
  under-return; exact scan within tenant is acceptable at fixture scale.

### Identity and demo personas

- RS256 verification only (JWT_PUBLIC_KEY env); the API never holds signing power. A setup
  script generates the keypair (private key git-ignored); a mint-token CLI issues demo JWTs; a
  seed script inserts two tenants and five personas: tenant A admin, tenant A member,
  restricted-file insider, restricted-file outsider, tenant B user. A real IdP's JWKS can replace
  the public key with zero code changes.
- Principal set = user:<sub> plus group:<g> for every group claim. Role: member or admin;
  ACL PATCH requires admin.

### Data model (original spec schema plus amendments)

- tenants, documents, chunks, ingestion_jobs as in spec v1.0 §2.7, with:
  - chunks.embedding vector(768); generated tsvector column (english) with GIN index; HNSW
    cosine index; tenant index.
  - unique (document_id, ordinal) on chunks — the upsert key making re-ingestion idempotent.
  - documents unique (tenant_id, content_hash) for per-tenant SHA-256 dedup.
  - RLS policies per the hardened shape above.
- Chunk metadata: ordinal, text, section, page_start, page_end, token_count, copied ACL fields.

### Ingestion flow

- Upload → size/quota check → SHA-256 hash → dedup reuse if hash exists in tenant → object store
  → document row (pending) + job → 202. Supported types pdf/html/docx/txt; others 415; oversize 413.
- Worker: processing → parse (keep pages/headings) → chunk structure-first then size
  (CHUNK_TOKENS=600, CHUNK_OVERLAP_TOKENS=80 defaults) → batch embed with retries/exponential
  backoff (INGEST_MAX_ATTEMPTS) → single-transaction upsert copying ACL fields → ready.
  Permanent failure → document failed with error, job retained.

### Query flow

- Authenticate → principals → transaction with tenant setting → embed question → dense + keyword
  retrieval (RETRIEVAL_CANDIDATES=40 each, same ACL predicate) → RRF fusion (RRF_K=60) → optional
  rerank → top_k (default 8) → numbered-chunk prompt → structured generation → verification →
  response with answer, abstained flag, citations, trace_id.
- Query rewrite and rate limiting are deliberately cut from v1 (no FR/AC behind them; keyword
  leg already covers exact tokens; Redis is queue-only). Documented as reasoned cuts in README.

### Generation and verification

- Structured output enforced mechanically: Ollama JSON-schema format mode + Pydantic validation
  of answer text and claims (each claim: chunk_ids + short quote); one repair retry on validation
  failure, then abstain.
- Citation verifier: every cited chunk id must be in the retrieved set; every quote must appear
  in the cited chunk's text after collapsing whitespace on both sides, case-sensitive substring
  match. Failures dropped/flagged; no valid citation remaining (or empty retrieval) → abstained
  response with short explanation, never a guessed answer.

### API contracts (as spec v1.0 §2.9)

- POST /v1/documents (multipart: file, title?, visibility=tenant|restricted, allowed_principals
  required when restricted) → 202 {document_id, job_id, status}; 415/413 errors.
- GET /v1/jobs/{job_id} → status, attempts, error, timestamps.
- PATCH /v1/documents/{document_id}/acl (admin) → updated visibility/principals.
- POST /v1/query {question, top_k=8, document_ids?} → {answer, abstained, citations[{chunk_id,
  document_id, title, page_start, page_end, quote}], trace_id}.
- GET /healthz (liveness), GET /readyz (DB + Redis + object store).
- Auth: Bearer JWT with sub, tenant_id, groups[], role; 401 on missing/invalid.

### Observability and evaluation

- Langfuse v3 self-hosted: web + worker + ClickHouse + dedicated Langfuse Postgres containers;
  reuses the app's Redis and S3 object store under separate namespaces. Langfuse state stays out of the
  app database.
- Spans per spec FR-17 (auth, retrieve_dense, retrieve_keyword, fuse, rerank, generate, verify;
  parse, chunk, embed, upsert). structlog JSON with request_id/tenant_id/trace_id; no document
  text or raw prompts in logs.
- Eval dataset: agent-drafted 40–60 items over committed fixtures (answerable / unanswerable /
  acl_negative across the five personas); LLM-assisted expansion over the EDGAR corpus only with
  programmatic verbatim verification of every gold passage. Item schema per spec §2.11.
- Judge: local qwen2.5:7b with strict rubric, calibrated against ~20 agent-drafted, user-approved
  human labels; judge–human agreement reported in README.
- Metrics: retrieval_hit_rate@k, faithfulness, citation_accuracy, abstention_correctness,
  acl_leak_rate (gate: exactly 0). Runs tagged with git SHA + config hash; quality thresholds set
  after first baseline. Real-model eval runs are a local scripted step; CI runs eval smoke on fakes.

### Corpus and demo

- Committed fixtures: ~10–20 real public filings (SEC EDGAR, public domain; 10-K HTML covered by
  the parser list) from 2–3 known companies, plus synthetic "internal memo" fixtures marked
  restricted. Separate EDGAR downloader script scales to 300+ documents for the bulk-ingestion
  acceptance criterion.
- Demo surface: FastAPI Swagger for exploration plus a dependency-light demo walkthrough script
  (httpx) printing the full narrative: ingest fixtures → member gets cited answer → outsider gets
  abstention on the ACL-negative question → tenant B gets nothing → admin PATCHes ACL → outsider
  now gets the answer → Langfuse trace links. README mirrors the path manually. No frontend.

### Deployment

- Compose services: api, worker (one shared image, different entrypoints), postgres (pgvector),
  redis, seaweedfs (S3 object store), ollama (+ model-pull init), langfuse stack. Non-root containers, health/readiness
  endpoints, env-only configuration, pinned lockfile.
- CI (GitHub Actions): lint → typecheck → unit/property → testcontainers integration → eval smoke
  on fakes → coverage gate (85%, configurable). Same commands runnable locally.
- Defaults: repository name rag-dd-platform, public GitHub repo, MIT license.

## Testing Decisions

Good tests assert external behavior at the highest reachable seam, never implementation details.
Four seams, justified — Seam 1 carries everything reachable through it; the others exist only for
behavior that is unreachable or untestable through Seam 1.

1. HTTP API boundary (primary): FastAPI app via httpx ASGI transport against real Postgres +
   Redis (testcontainers) with deterministic fake providers. Covers auth failures, upload
   validation/dedup, job lifecycle visibility, ACL PATCH authorization and effect, query response
   schema, ACL enforcement in retrieval, abstention, health endpoints. The eval runner and the
   demo walkthrough drive this same seam — no parallel integration path.
2. Worker job function: the ARQ task callable invoked directly (same fakes, real DB/S3 store) for
   retry-with-backoff, idempotent re-run (atomic chunk replacement), and failure-path marking.
   Re-running a job is not reachable through the API, hence this seam.
3. Pure domain functions: chunker (boundaries, overlap, page/section metadata), principal builder,
   ACL predicate builder, RRF fusion, citation verifier (fabricated id, altered quote) — unit
   tests plus hypothesis property tests: for random principals and documents, no unauthorized
   chunk id is ever returned. Mandated by spec §2.12; no I/O.
4. Direct SQL against real Postgres: RLS backstop only — a query omitting the tenant filter
   returns zero rows under the non-owner app role; unset tenant setting fails closed; cross-tenant
   queries return nothing with RLS enabled and also when only the SQL predicate is relied on.
   Deliberately below the API because the API always sets the filter.

- Integration scenarios (testcontainers): ingest fixture corpus; retrieval respects ACL; ACL
  PATCH takes effect immediately; cross-tenant isolation; RLS backstop.
- Eval smoke in CI on a small fixture dataset with fake providers; full real-model eval is a
  local scripted run posted to Langfuse.
- Coverage gate: pytest --cov --cov-fail-under=85 (configurable), enforced in CI.
- Prior art: none (greenfield). Spec v1.0 §2.12 is the authoritative test inventory; the demo
  walkthrough doubles as an end-to-end smoke test.
- Acceptance criteria AC-1…AC-9 from spec v1.0 remain the definition of done, including:
  300+ document batch ingestion without blocking API requests; acl_leak_rate = 0 on the full
  eval run; tenant isolation with and without RLS reliance; ACL change effective next query;
  verifier rejects fabricated ids/altered quotes; comparable Langfuse eval runs tagged with
  git SHA + config hash; compose up + healthy readyz; CI coverage gate; JSON logs with
  request_id and no document text.

## Out of Scope

- Frontend UI of any kind (demo is Swagger + scripted transcript).
- Billing, OCR for scanned images, model fine-tuning.
- Identity provider implementation (JWT verification only; RS256 keypair + mint CLI for demo).
- Query rewrite and rate limiting (deliberate v1 cuts, documented in README).
- Reranker enabled by default (interface exists; experimentation is a later eval-driven step).
- Hot-swapping embedding dimension (fixed per deployment; change = re-embed + migration).
- Production ops hardening beyond what is demonstrable (migration safety runbooks, quota
  systems, multi-region, etc.).
- Paid APIs or services of any kind; CI never runs real models.

## Further Notes

- Build order (spec §2.14 adapted): skeleton/compose → data model + auth → ingestion plumbing →
  real pipeline → retrieval + ACL tests → generation + verifier → tracing → eval + baseline →
  demo + 300-doc scale + reranker experiment → coverage/polish/README.
- Hardware context for sizing: RTX 4060 Laptop (8 GB VRAM), 32 GB RAM, i5-13500HX, Docker 28.3.0
  (WSL2 GPU passthrough), Python 3.12.2. The full stack including Langfuse v3 + ClickHouse fits.
- Latency targets (NFR-5) are defined after a baseline measurement, never assumed.
- The five amendments (RLS hardening, upsert key, quote normalization, JSON-schema enforcement,
  vector(768) + iterative scan) override the original spec text wherever they conflict.
- All decisions were locked in a grilling session on 2026-11-26 and are recorded in project
  memory; this spec is their consolidated, implementable form.