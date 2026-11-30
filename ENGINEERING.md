# rag-dd-platform — engineering notes

The full design record: implementation detail, measured evidence, trade-offs, and the
acceptance trail. Condensed overview and quickstart: [README](README.md).

Multi-tenant RAG due-diligence Q&A backend. Answers are grounded in authorized documents with
verified citations; access control is enforced inside the retrieval SQL itself, with Postgres
row-level security as a database-enforced backstop. The whole stack runs locally at near-zero
cost: local models via Ollama, self-hosted observability, committed fixture documents.

Spec of record: [`specs/rag-dd-platform-v1.md`](specs/rag-dd-platform-v1.md).
Ticket board: [`.scratch/rag-dd-platform/issues/`](.scratch/rag-dd-platform/issues/).
Acceptance evidence (AC-1…AC-9, NFRs): [ACCEPTANCE.md](ACCEPTANCE.md).

**Status:** acceptance-verified (ticket 16) — every acceptance criterion
re-verified with recorded evidence: [ACCEPTANCE.md](ACCEPTANCE.md).
`POST /v1/documents` accepts multipart uploads
(202 + document/job ids, no inline parsing), stores the raw file in the object store keyed by
tenant + document id, and enqueues an ARQ job. The worker fetches the object, parses and
chunks it, embeds the chunks via Ollama (`nomic-embed-text`), and upserts them in one
transaction with the document's ACL fields copied onto every chunk, then marks the document
ready — observable via `GET /v1/jobs/{id}` (tenant + document-visibility checked — the jobs
table has no RLS). Transient failures retry with exponential backoff; permanent failures mark
the document failed and retain the job. Per-tenant SHA-256 dedup reuses a document only for
authorized callers; unauthorized duplicates get a generic 409 and uploads never widen an ACL.
`POST /v1/query` embeds the question, runs hybrid retrieval (dense + keyword, the ACL
predicate inside both SQL legs) fused with RRF, generates a structured answer from ONLY the
authorized numbered chunks (Ollama JSON-schema mode + Pydantic validation, one repair retry),
and verifies every citation — fabricated chunk ids and altered quotes are dropped, and empty
retrieval or zero surviving citations abstains with an explanation instead of guessing.
`PATCH /v1/documents/{id}/acl` (admin only; members get 403) updates the document and ALL
its chunks in one transaction, so a grant or revoke applies to the very next query with no
re-ingestion — the restricted-file outsider's abstention flips to a cited answer and back
as the admin grants and revokes the outsider's principal. Validation mirrors the upload
rules (`restricted` requires `allowed_principals`). Every query and every ingestion attempt
is traced in self-hosted Langfuse v3, and the `trace_id` in the query response (and in
`GET /v1/jobs/{id}`) links straight to the trace. A rate-capped EDGAR downloader scales the
corpus to 300+ real 10-K filings, and a scripted bulk run ingests them through the normal
upload path while probing that the API never blocks (see below). A leak-gated eval runner
measures retrieval, citation, and abstention quality over the frozen corpus and records
comparable Langfuse dataset runs (see below). A one-command demo walkthrough
(`scripts/demo.py`) prints the whole security story — cited answer, outsider abstention,
cross-tenant emptiness, a live ACL grant flipping the answer — as a readable transcript with
Langfuse trace links, and doubles as the CI end-to-end smoke test (see below).

## Architecture

One image, two entrypoints (api + worker); access control is enforced in the
retrieval SQL itself, with Postgres RLS as a database-enforced tenant backstop.

```text
Swagger / scripts (demo, eval, bulk ingest)
  │  Bearer JWT — RS256 verify only (the API never signs);
  │  principals = user:<sub> + group:<g> from verified claims
  ▼
api (FastAPI, non-root)
  ├─ POST /v1/documents   validate → SHA-256 → per-tenant dedup → S3 → 202 + job
  ├─ POST /v1/query       embed question → dense + keyword retrieval → RRF fuse
  │                       → [rerank slot: OFF] → numbered-chunk prompt → LLM
  │                       → citation verifier → answer | abstention + trace_id
  ├─ PATCH /v1/documents/{id}/acl   admin only; document + ALL chunks, one txn
  └─ GET /healthz · /readyz (DB + Redis + S3) · /v1/jobs/{id}
  │
  ├── PostgreSQL 16 + pgvector   documents/chunks; the ACL predicate lives in
  │     the WHERE clause of BOTH retrieval legs (filter before ranking);
  │     FORCE ROW LEVEL SECURITY backstop — non-owner app role, transaction-local
  │     tenant GUC, unset setting fails closed to zero rows
  ├── Redis 7                  ARQ job queue (db 0); Langfuse reuses db 1
  ├── SeaweedFS (S3)           raw files, keyed tenant/document (rag-documents
  │     bucket); Langfuse media/events in a separate bucket
  ▼
worker (same image, ARQ entrypoint)
  fetch → parse (pages/headings) → structure-first chunk → embed (bounded
  concurrency) → atomic upsert on (document_id, ordinal), ACL copied onto
  every chunk → ready; transient failures retry with exponential backoff
  │
  ▼
Ollama (GPU)   nomic-embed-text (768 d) + qwen2.5:7b-instruct (8192 ctx)

Langfuse v3 (web + worker + ClickHouse + dedicated Postgres)
  ◀── background span export from api/worker — a slow or dead Langfuse
      never blocks a request; LANGFUSE_ENABLED=false turns tracing off
```

Five independent access-control layers: (1) the ACL predicate inside both
retrieval SQL legs, (2) forced RLS as the tenant backstop, (3) the ACL copied
onto every chunk (no join needed; PATCH updates document + chunks atomically),
(4) only authorized chunks enter the prompt, (5) the citation verifier rejects
any chunk id outside the retrieved set. Logs and span payloads carry ids and
counts only — never document text or prompts (AC-9, enforced by a test).

## Quickstart (reviewer path)

Prerequisites: Docker with Compose v2 (GPU optional but recommended for Ollama).

```bash
docker compose up --build
```

This starts:

| Service    | Image                          | Purpose                                    |
| ---------- | ------------------------------ | ------------------------------------------ |
| `migrate`  | same image, one-shot           | ensures the app role, runs Alembic as owner |
| `api`      | built from this repo           | FastAPI service (`:8000`)                  |
| `worker`   | same image, ARQ entrypoint     | ingestion worker: parse → chunk → embed → atomic upsert |
| `postgres` | `pgvector/pgvector:0.8.0-pg16` | PostgreSQL 16 + pgvector 0.8               |
| `redis`    | `redis:7.4-alpine`             | ARQ job queue                              |
| `seaweedfs` | `chrislusf/seaweedfs:4.55`    | S3-compatible object store (`:8333`)       |
| `ollama`   | `ollama/ollama:0.40.18`        | local model server (`:11434`, GPU)         |
| `ollama-init` | same Ollama image           | one-shot pull of `qwen2.5:7b-instruct` and `nomic-embed-text` |
| `langfuse-web` | `langfuse/langfuse:3.227.1` | observability UI + ingestion API (`:3000`) |
| `langfuse-worker` | `langfuse/langfuse-worker:3.227.1` | Langfuse async processing (own container) |
| `langfuse-clickhouse` | `clickhouse/clickhouse-server:26.3.62.3` | Langfuse analytics store |
| `langfuse-postgres` | `postgres:17.12-alpine`   | dedicated Langfuse metadata DB             |
| `langfuse-s3-init` | same app image, one-shot | creates the `langfuse` bucket in the shared S3 store |

The S3 bucket is ensured at API startup (no init container needed). SeaweedFS replaces MinIO:
MinIO withdrew its public Docker images in 2026; the app's S3 contract (aioboto3) is unchanged.

First start downloads ~5 GB of models; afterwards everything is offline.

No NVIDIA GPU? Use the CPU override (slower generation, everything else identical):

```bash
docker compose -f docker-compose.yml -f docker-compose.cpu.yml up --build
```

- Liveness: `GET http://localhost:8000/healthz`
- Readiness (DB + Redis + object store): `GET http://localhost:8000/readyz`
- Swagger UI: `http://localhost:8000/docs`

Configuration is environment-only; see [`.env.example`](.env.example) for the variables and
their local defaults.

### Identity setup (demo tokens)

The API verifies RS256 JWTs only — it never holds signing power. Generate the demo keypair,
seed the tenants, and mint a persona token:

```bash
uv sync                                # host tooling for the demo scripts
cp .env.example .env                   # Windows: copy .env.example .env
uv run python scripts/setup_keys.py    # keypair into keys/ (git-ignored); JWT_PUBLIC_KEY -> .env
docker compose up --build -d           # (re)start so the api picks up JWT_PUBLIC_KEY
uv run python scripts/seed.py          # migrate + two demo tenants (idempotent)
uv run python scripts/mint_token.py --persona member-a
```

Paste the printed token into Swagger's **Authorize** dialog (`Bearer <token>`), then call
`GET /v1/documents`, upload a file with `POST /v1/documents` (multipart; `visibility=restricted`
requires a comma-separated `allowed_principals` list), poll `GET /v1/jobs/{job_id}`, and —
with an admin token — grant or revoke access via `PATCH /v1/documents/{id}/acl` (JSON body:
`visibility` plus an `allowed_principals` list).
Without a valid token every `/v1` route returns 401; until `JWT_PUBLIC_KEY` is set the API
fails closed. A real IdP's public key can replace the demo key with zero code changes.

### Parsing and chunking

Parsers and the chunker are pure functions (`app/parsers.py`, `app/chunker.py`): bytes in,
page/heading-preserving blocks out, then structure-first chunks (sections are never crossed;
within a section, token-size windows with overlap). `CHUNK_TOKENS` / `CHUNK_OVERLAP_TOKENS`
(defaults 600 / 80 ≈ 13%) are env-configurable. Reasoned trade-offs:

- **Token counts are a local word/punctuation approximation**, not a BPE tokenizer — tiktoken
  downloads encoding files at runtime, which would break the offline, deterministic test seam.
- **PDF headings are a font heuristic** (noticeably larger than the body font, or bold
  ALL-CAPS). Bold title-case headings at body size are missed; wrapped lines merge into
  paragraphs by vertical gap. HTML/DOCX carry no stored pagination, so their blocks report
  page 1; TXT pages split on form feeds and headings are ATX markers or short letters-only
  ALL-CAPS lines (amount/ticker lines can't fabricate sections).
- **HTML captures residual text** outside block tags (bare `div`/`font` content, routine in
  EDGAR filings) so no passage is silently dropped.

Parser fixtures (one per type) are committed under `tests/fixtures/parsers/` and regenerable
with `uv run python scripts/make_parser_fixtures.py`. A real public-domain SEC filing
(Apple FY2024 10-K, `tests/fixtures/filings/aapl-20240928.htm`) exercises the full pipeline.

### Ingestion pipeline

The ARQ worker (`app/worker.py`) turns an uploaded object into authorized, embedded chunks:

1. Fetch the raw object from the S3 store; parse and chunk with the pure functions above.
2. Embed in batches of `EMBED_BATCH_SIZE` (default 32) through the `Embedder` interface
   (`app/providers.py`). Batches run in parallel behind a worker-wide semaphore
   (`EMBED_CONCURRENCY`, default 4) shared by all jobs, so bulk ingestion never overwhelms
   the model server; up to `INGEST_CONCURRENCY` (default 4) jobs run concurrently.
3. Upsert all chunks in **one transaction** on the `(document_id, ordinal)` key, copying
   `tenant_id`, `visibility`, and `allowed_principals` from the document onto every chunk,
   deleting any higher ordinals left by a previous run, and setting the document ready in
   the same commit. Re-running a job replaces the chunk set atomically — no duplicates, no
   half-written state.

Embeddings use `nomic-embed-text` (768 dimensions, fixed per deployment). The model card
**requires task prefixes**: documents embed as `search_document: <text>`, queries as
`search_query: <text>`; both are applied inside the embedder so call sites pass raw text
(a prefix mismatch silently lowers retrieval hit rate). A deterministic sha256-seeded
`FakeEmbedder` produces stable normalized vectors offline for tests and CI.

Failure handling: transient failures (embedder hiccups, S3/DB blips) retry with exponential
backoff (`INGEST_RETRY_BASE_S`, doubling) up to `INGEST_MAX_ATTEMPTS` (default 3); permanent
failures (unreadable bytes, missing object) fail fast. Either way the document is marked
`failed` with an error message and the job row is retained for inspection. Error messages
carry ids and safe descriptions only — never document text.

### EDGAR scale corpus (bulk ingestion, AC-1)

`scripts/download_edgar.py` acquires 300+ real public SEC EDGAR filings with proper
etiquette: a descriptive User-Agent identifying the project and contact, and a conservative
request-rate cap (default **4 requests/s**, refused above SEC's 10 requests/s fair-access
ceiling). The UA must be the plain `Name email@domain` shape — SEC's edge returns
`403 Undeclared Automated Tool` for versioned/parenthesized UAs and noreply addresses
(verified live); `--contact` / `EDGAR_CONTACT` override the address. Downloads are
resumable: `data/edgar/manifest.json` records every filing (accession, CIK, form, filing
date, source URL, local path, **SHA-256**, size) after each file, and a re-run verifies the
bytes on disk against the manifest and skips what is complete.

```bash
uv run python scripts/download_edgar.py            # 320 10-Ks, round-robin across ~150 large caps
uv run python scripts/bulk_ingest.py               # ingest them all + responsiveness probe
```

The corpus is git-ignored (`data/edgar/`, ~1.4 GB); the manifest is the durable artifact the
corpus-freeze ticket pins (document ids + content hashes). Selection is round-robin across
companies (newest 10-K of every company first), so even a partial download spans every
sector. `MAX_UPLOAD_MB` defaults to **50** so real multi-MB 10-K HTML passes validation.

`scripts/bulk_ingest.py` uploads every manifest filing through the **normal upload path**
(`POST /v1/documents`, dedup included), tracks every job to `ready` or `failed`, and —
concurrently with the whole run — probes `GET /healthz`, `GET /v1/documents`, and
`GET /v1/jobs/{id}` every 0.5 s, recording each latency. A probe counts as blocked if it
errors, times out, returns non-200, or exceeds 5 s. The report
(`data/edgar/bulk-ingest-report.json`) pairs every document id with its content hash and
records status counts, probe percentiles, and wall-clock cost.

Measured on the dev laptop (RTX 4060 8 GB, 32 GB RAM, Docker/WSL2, real Ollama
`nomic-embed-text`), 320 10-Ks / 147 companies / 1.42 GB (largest 18.3 MB, median 3.5 MB):

- Download: 122 s at 4 requests/s; a re-run verified all 320 SHA-256s and re-downloaded nothing.
- Bulk ingestion: **320/320 jobs `ready`, 0 failed**, through the normal upload path.
  Wall clock **2698 s (~45 min)** — upload phase 61 s, the rest is parse/chunk/embed/upsert
  in the worker (~8.4 s per document at `INGEST_CONCURRENCY=4`). Embedding time measured
  directly from the 320 Langfuse ingest traces' `embed` spans: **8852 s total (147.5 min),
  mean 27.7 s/document** — 3.28× the wall clock, i.e. embedding dominates the batch.
- Responsiveness during the whole run: **10,322 probes, 0 blocked** —
  healthz p50/p95/max = 31/109/687 ms, list = 140/297/906 ms, jobs = 109/219/766 ms
  (probe timeout 10 s, blocked threshold 5 s).

**Ticket-16 re-verification — through the query path.** Ticket 10's probe could
only exercise list/jobs/healthz; the actual AC-1 guarantee is that *queries*
keep working during bulk ingestion. The re-run adds a concurrent `POST /v1/query`
probe (the approved Apple-segments dataset item) with its own latency budget,
and records per-upload latencies (the NFR-5 upload baseline). Because upload
dedup reuses ready documents without re-ingesting, the proof ran against a
**disposable isolated stack** (`docker-compose.ac1.yml`: fresh volumes, api
`:8001`, shared Ollama, no Langfuse) — the frozen corpus and every committed
eval artifact stayed untouched. Result (2026-11-27, git `026196a`):
**320/320 ready, 0 failed** in 2688 s; **12,566 cheap probes, 0 blocked**
(healthz p95 47 ms, list 187 ms, jobs 125 ms); **278 query probes, 275 answered
with citations, 0 abstentions** — query p50 8.6 s / **p95 11.4 s**, i.e. the
query path held its idle-range latency (p95 12.48 s) throughout the ingestion.
4 tail probes (1.4%, all in the cold-start first 4 minutes) exceeded the
provisional 20 s per-request budget; the server-side analysis and the NFR-5
targets derived from these measurements: [Latency targets](#latency-targets-nfr-5).
Evidence: `eval/ac1-bulk-ingest-report.json`; method and reproduction commands:
`eval/README.md` "AC-1 re-verification"; full criterion map: [ACCEPTANCE.md](ACCEPTANCE.md).

### Corpus freeze and eval dataset

`scripts/freeze_corpus.py` pins the whole eval corpus — 320 EDGAR 10-Ks, 9 committed
filing fixtures (AAPL/AMD/IBM × 3 years, byte-identical to their EDGAR twins so hash dedup
keeps ingest idempotent), and 3 synthetic restricted memos — into `eval/corpus-manifest.json`
(corpus keys + SHA-256, cross-checked against the bulk-ingest report: every document `ready`).
Any later corpus change invalidates the gold passages, so the freeze gates the eval runner
and the demo.

`eval/dataset-v1.json` is the agent-drafted gold dataset: **53 items** (34 answerable,
9 acl_negative, 10 unanswerable) across all five seeded personas. Every gold passage is
verified verbatim against production parse + chunk output with the citation verifier's exact
match rule (whitespace-collapsed, case-sensitive, single chunk); acl_negative passages are
additionally proven absent from every other corpus document. Unanswerable items carry either
absent-fact probes checked corpus-wide (7 items) or a cross-tenant caller with no accessible
documents (3 items). `scripts/verify_eval_dataset.py` runs the full
323-document scan and writes `eval/verification-report.json`; CI runs the corpus-free subset.
The freeze and dataset are **human-gated** — see `eval/README.md` for the approval record
(approved 2026-11-27).

### Eval runner (leak-gated, comparable runs)

`scripts/run_eval.py` drives the same `POST /v1/query` path as the demo over the frozen
323-document corpus with the approved 53-item dataset, as the five seeded personas. It
computes `retrieval_hit_rate@k` (gold document in the top-k retrieved set, read from the
query trace), `citation_accuracy` (cited gold document + gold passage under the verifier's
whitespace/case rule, extended bidirectionally), and `abstention_correctness`, and **tracks
the abstention rate explicitly** —
a monitored signal, never a failure by itself. `acl_leak_rate` is a **hard gate**: any
restricted document retrieved or cited by an unauthorized caller (or any document unknown
to the freeze — fail closed) fails the run regardless of every other score. CI proves the
gate bites with a deliberately leaky reranker configuration, on both the citation and the
retrieval-only paths.

Every run is a Langfuse dataset run tagged with the git SHA and a config hash (chunk
window, embedding model, LLM, reranker flag, prompt version, provider mode, top_k, judge
model, judge rubric version) plus the dataset/manifest SHA-256, with per-item scores on the
app's own query traces — any two runs over the same dataset + config are comparable.
Quality thresholds are proposed from the first baseline run and user-approved, never set
before. CI runs a free, GPU-less eval smoke (`pytest -m eval_smoke`) on the deterministic
fake providers over an isolated fixture corpus. Definitions, run instructions, and reports:
`eval/README.md`, `eval/runs/`.

**Faithfulness judge (ticket 13).** Answered items are also scored for faithfulness by the
local `qwen2.5:7b` as judge with a strict rubric: the answer is decomposed into atomic
claims, each verdicted against the retrieved context (supported fraction, 0–1). The
context join is ids-only in the trace (`retrieved_chunk_ids`, AC-9) plus a read-only
ACL-scoped chunk-text fetch — the judge never sees text the caller could not retrieve.
Judge failures degrade the item's score to `None` with a recorded error and never fail the
run; CI uses a deterministic fake judge. Faithfulness is tracked, never gated. Because a
7B judging its own output is noisy and self-lenient, the judge is **calibrated against 20
agent-drafted, user-approved human labels** (human gate, approved 2026-11-27): on 31
judge-decomposed claims the judge–human **claim agreement is 0.839**, exact item match
0.80, mean |score difference| 0.142, bias +0.042 (mildly self-lenient). So run-level
faithfulness (0.783 on the
[first judge-enabled 53-item run](http://localhost:3000/project/rag-dd-platform/datasets/rag-dd-eval/runs/eval-v1-527163b9-bd56144f-20261127T180006Z),
23 answered items judged) is a usable trend signal at roughly ±0.14 per-item resolution —
not a precise per-item truth.
The calibration sample, review sheet, and agreement report are committed artifacts:
`eval/calibration-v1.json`, `eval/calibration-v1-review.md`, `eval/calibration-report.json`;
details and the approval record in `eval/README.md`.

**Baseline (2026-11-27, real models, 53 items, `top_k=8`, reranker off):** two official runs
at git `136f3f85` / config `ce9d4592` (the second with the recorder fix still uncommitted —
`git_dirty: true`), both PASS with `acl_leak_rate = 0.0` — `retrieval_hit_rate@8` 0.941,
`citation_accuracy` 0.526 / 0.550, `abstention_correctness` 0.679 / 0.698, abstention rate
0.604 / 0.585 (tracked, never gated). The approved regression floors in `eval/thresholds.json`
are 0.85 / 0.40 / 0.60; the leak gate stays hard at zero. The dominant quality gap is
over-abstention on answerable items (~14 of 34), which the judge ticket addresses. Baseline
table, approval record, and the Langfuse run-level-score visibility caveat: `eval/README.md`.
Langfuse run links (self-hosted — stack up, demo login from [Tracing](#tracing-langfuse-v3)):
[`…20261127T005429Z`](http://localhost:3000/project/rag-dd-platform/datasets/rag-dd-eval/runs/eval-v1-136f3f85-ce9d4592-20261127T005429Z)
and [`…20261127T010536Z`](http://localhost:3000/project/rag-dd-platform/datasets/rag-dd-eval/runs/eval-v1-136f3f85-ce9d4592-20261127T010536Z).

**Acceptance run (ticket 16, 2026-11-27):**
[`eval-v1-17d90a1f-bd56144f-20261127T221250Z`](http://localhost:3000/project/rag-dd-platform/datasets/rag-dd-eval/runs/eval-v1-17d90a1f-bd56144f-20261127T221250Z)
— **PASS** at git `17d90a1f` (clean tree), real models + judge over the frozen
corpus: `acl_leak_rate` **0.0**, `retrieval_hit_rate@8` 0.941,
`citation_accuracy` 0.500, `abstention_correctness` 0.679, faithfulness 0.783
(23 judged); all approved floors hold, dataset/manifest/config hashes
byte-identical to the ticket-13/15 runs (comparable), recording verified in
ClickHouse (53 items, one run-level score per metric). The full
criterion-by-criterion evidence map: [ACCEPTANCE.md](ACCEPTANCE.md).

### Reranker experiment (ticket 15)

The optional rerank slot (FR-12) is implemented: a small in-process ONNX cross-encoder
(`ms-marco-MiniLM-L-6-v2`, dynamically quantized, ~23 MB, CPU) behind the same `Reranker`
interface, **off by default** (`RERANK_ENABLED`). `uv run python scripts/download_reranker.py`
fetches the model + tokenizer SHA-256-pinned into `models/reranker/` (git-ignored; compose
mounts it read-only at `/app/models`). The slot reorders the already-authorized candidate set
between RRF fusion and the `top_k` cut — a stable descending sort that is structurally a
permutation: ranking can move, membership never does (hypothesis properties at the
pure-function seam, plus an API-seam test asserting the retrieved document set is identical
with the slot on/off and that an outsider still gets zero sources under a reversing
reranker). Model failure is a 503, not an abstention; fake provider mode swaps in a
deterministic keyword-overlap `FakeReranker`, so CI never needs model files.

**The experiment (2026-11-27, real models, 53 items, `top_k=8`, frozen 323-doc corpus):**
two comparable Langfuse runs at git `e870eec7`, identical dataset + manifest hashes, config
hashes differing only in `rerank_enabled` (`bd56144f` off / `5f3f380e` on). The ON run
records `git_dirty: true` — the only uncommitted changes were a fix to the latency
proof script and the new OFF report, no serving code — preserved for provenance like
the ticket-12 baseline.

| Metric                          | rerank off        | rerank on         | Δ          |
| ------------------------------- | ----------------- | ----------------- | ---------- |
| `retrieval_hit_rate@8` (primary)| **0.941**         | **0.853**         | **−0.088** |
| `citation_accuracy`             | 0.500             | 0.611             | +0.111     |
| `abstention_correctness`        | 0.679             | 0.642             | −0.038     |
| `acl_leak_rate` (hard gate)     | 0.0               | 0.0               | 0          |
| `abstention_rate` (tracked)     | 0.566             | 0.604             | +0.038     |
| `faithfulness` (tracked)        | 0.783 (23 judged) | 0.909 (21 judged) | +0.126     |
| query p50 / p95                 | 7.59 s / 12.48 s  | 10.52 s / 17.67 s | +5.19 s p95|

**Decision: keep it OFF.** Hit rate is the reranker's primary metric, and it dropped 8.8
points — 4 gold documents fell out of the top-8 (1 recovered), landing 0.3 points above the
approved 0.85 regression floor. The cross-encoder orders evidence better *when the gold
document survives the cut* (citation accuracy +11.1 points; faithfulness up, but on a
changed answer set — 23 vs 21 judged items, so a trend, not a paired comparison), and that
does not compensate for losing the document itself. The CPU span adds ~2 s median / 3.3 s
p95 per query (rerank span p50 1.99 s, p95 3.29 s over ~40 candidates). The likely culprit
is truncation: MiniLM caps at 512 pair tokens while chunks are 600 tokens, so evidence in a
chunk's tail is invisible to the scorer — windowed max-pool scoring or a finance-domain
cross-encoder is the tuning path if rerank is revisited. Security held throughout: zero
leaks in both runs, and the acl_negative items the ON run answered were grounded in
authorized documents (abstention misses, not leaks — the reranker can only reorder what the
ACL already admitted). Reports: `eval/runs/eval-v1-e870eec7-*.json`; run details, per-item
flips, and the latency method in `eval/README.md`. Langfuse runs:
[off](http://localhost:3000/project/rag-dd-platform/datasets/rag-dd-eval/runs/eval-v1-e870eec7-bd56144f-20261127T194500Z)
/ [on](http://localhost:3000/project/rag-dd-platform/datasets/rag-dd-eval/runs/eval-v1-e870eec7-5f3f380e-20261127T200051Z).

### Tracing (Langfuse v3)

Every query runs inside **one Langfuse trace** with spans `auth`, `embed_query`,
`retrieve_dense`, `retrieve_keyword`, `fuse`, `rerank` (only when enabled), `generate`,
`verify`; every ingestion attempt gets `fetch`, `parse`, `chunk`, `embed`, `upsert` spans
(`app/tracing.py`, FR-17/FR-18). The trace id is the request id — a 32-hex UUID — so the
`trace_id` in the query response, the `X-Request-ID` header, and every log line all point at
the same trace. Ingestion jobs persist their latest attempt's `trace_id` on the job row,
surfaced by `GET /v1/jobs/{id}`. Open `http://localhost:3000`, log in with the headlessly
provisioned demo account (`demo@rag-dd.local` / `local-dev-password`), and search the trace
id from any response.

Topology (spec decision): `langfuse-web` + `langfuse-worker` + dedicated ClickHouse +
dedicated Postgres; the app's Redis and SeaweedFS are **reused under separate namespaces**
(Redis db 1 vs the queue's db 0; bucket `langfuse` vs `rag-documents`). Langfuse state never
touches the app database. Images are pinned (`langfuse 3.227.1`, the last v3 line — the
project standardizes on v3, not the newer v4).

Idle footprint, measured on the dev laptop (32 GB RAM, RTX 4060 8 GB, Docker/WSL2 VM
15.5 GiB, Ollama with `qwen2.5:7b-instruct` + `nomic-embed-text` resident): the Langfuse
stack adds **≈ 2.4 GiB** — web ≈ 940 MiB, ClickHouse ≈ 900 MiB, worker ≈ 460 MiB, its
Postgres ≈ 95 MiB — next to Ollama's ≈ 5.7 GiB and the app stack's ≈ 0.7 GiB (≈ 8.8 GiB
total). ClickHouse keeps a low background CPU hum (queue ticks + merges); everything fits
comfortably. Reviewer-runnable proof that response trace ids resolve to real traces with
all spans: `uv run python scripts/verify_tracing.py` (needs the running stack + identity
setup; never part of CI).

The app never hard-depends on Langfuse: spans are created in-memory and exported by SDK
background threads, so a slow or dead Langfuse cannot block or fail a request (proven by a
test against an unreachable host). `LANGFUSE_ENABLED=false` turns tracing off entirely —
the no-op tracer is also the default for tests and CI, which never run Langfuse.

Log hygiene (AC-9, enforced by a test): every line is structlog JSON carrying
`request_id`/`trace_id` (plus `tenant_id` once authenticated, and `job_id`/`document_id` on
worker lines). Document text and raw prompts never appear in logs; span payloads carry ids,
counts, and model names only. The trace itself carries the question and final answer —
Langfuse is the access-controlled observability store, not a log sink.

### Demo personas

Two tenants, five personas (fixed UUIDs in [`app/personas.py`](app/personas.py), shared by the
seed script, mint CLI, tests, and the later demo walkthrough). Personas are JWT claim sets —
there is no users table and no identity provider.

| Persona    | Tenant | Role   | Groups                          | Sees restricted demo docs |
| ---------- | ------ | ------ | ------------------------------- | ------------------------- |
| `admin-a`  | A      | admin  | `deal-team`                     | no (principal-scoped)     |
| `member-a` | A      | member | `research`                      | no                        |
| `insider`  | A      | member | `research`, `deal-confidential` | **yes**                   |
| `outsider` | A      | member | `research`                      | no                        |
| `user-b`   | B      | member | `research`                      | nothing of tenant A       |

### Demo walkthrough (the security story in one command)

`scripts/demo.py` prints the whole guarantee narrative as a readable transcript against the
running stack — ingest the frozen fixtures, then watch access control happen live:

```bash
uv run python scripts/demo.py
```

Prerequisites: the compose stack up + identity setup (above). The script ingests the 12
committed fixtures itself (idempotent content-hash dedup) — the EDGAR scale corpus is **not**
required — and works offline once the models are pulled. No new dependencies (httpx is already
in the stack); no paid services anywhere in the path. The transcript, with the real local
models on the dev laptop:

1. **Tenant A member** asks Apple's reportable segments → **cited answer**.
2. **Restricted-file outsider** asks the Project Falcon price (the answer lives only in the
   restricted memo) → **abstention** ("No authorized documents are available...").
3. **Tenant B user** asks the same Apple question → **nothing** (cross-tenant isolation;
   tenant B has no documents).
4. **admin-a** PATCHes the memo's ACL to add `group:research`.
5. The **same outsider** asks again → **cited answer from the memo** (AC-4 live): "42.50 USD
   per share", quoted verbatim from `memo-project-falcon`.
6. **admin-a** revokes back to `group:deal-confidential`, restoring the freeze.
7. The outsider asks once more → **abstention again**.

Every query step prints its Langfuse trace link
(`http://localhost:3000/project/rag-dd-platform/traces/<trace_id>`). The ids are the same
`trace_id` the query API returns, so they resolve to the real traces with all FR-17 spans
(`auth`, `embed_query`, `retrieve_dense`, `retrieve_keyword`, `fuse`, `generate`, `verify`).
Excerpt from a live run:

```text
=== 5. The same outsider asks again — the grant flips the answer (AC-4) ===
Restricted-file outsider (outsider) asks:
  Q: What price per share is Alpha Capital proposing to pay for Northwind Analytics under Project Falcon?
  ANSWERED (1 citation(s))
  A: Alpha Capital is proposing to pay 42.50 USD per share for Northwind Analytics under Project Falcon.
  cite: memo-project-falcon.txt — "The proposed consideration is 1.85 billion USD in cash, equivalent to 42.50 USD per share on a fully diluted basis."
  guarantee: after the grant, outsider cites the memo (AC-4) -> OK
  trace: http://localhost:3000/project/rag-dd-platform/traces/ebdf5c9414f744409b50384aa99aaf57
```

The walkthrough is also the **CI end-to-end smoke test** (`pytest -m demo_smoke`,
`tests/test_demo.py`): the same narrative runs on the deterministic fake providers over an
isolated fixture corpus, asserting the provider-independent guarantees — member cited answer;
outsider abstains before the grant and after the revoke; tenant B empty; the grant flips the
answer to a memo citation. The outsider's ACL question is scoped to the memo via `document_ids`
(the same technique the eval smoke uses) so the flip is crisp on the fakes; the ACL still blocks
the memo for the unauthorized caller, so the scoped query leaks nothing. A failure-injection
test proves the smoke bites when a guarantee breaks and that the ACL is restored either way.

#### The same path by hand (mint-token CLI + Swagger)

A reviewer can reproduce the scripted path manually. First ingest the committed fixtures (the
script does this itself; by hand it is one idempotent command — the EDGAR corpus is not needed):

```bash
uv run python scripts/ingest_fixtures.py    # 0. the 12 frozen fixtures -> ready
```

Then mint a persona token, paste it into Swagger's **Authorize** dialog (`Bearer <token>`), and
call the endpoints. The two questions are the approved dataset items the script uses:

- **Apple question** (member-a and user-b): `POST /v1/query` with
  `{"question":"What are Apple's reportable segments according to its fiscal 2024 Form 10-K?"}`.
- **Falcon question** (outsider): `POST /v1/query` with
  `{"question":"What price per share is Alpha Capital proposing to pay for Northwind Analytics under Project Falcon?","document_ids":["<memo_id>"]}`.

```bash
uv run python scripts/mint_token.py --persona member-a   # 1. Apple question -> cited answer
uv run python scripts/mint_token.py --persona outsider   # 2. Falcon question -> abstention
uv run python scripts/mint_token.py --persona user-b     # 3. Apple question -> nothing
uv run python scripts/mint_token.py --persona admin-a    # 4. PATCH the memo ACL (below)
```

Find `{memo_id}` via `GET /v1/documents` as the **insider** (the restricted memo is
`memo-project-falcon.txt`). As **admin-a**, `PATCH /v1/documents/{memo_id}/acl` with
`{"visibility":"restricted","allowed_principals":["group:deal-confidential","group:research"]}`
grants the research group; the outsider's very next Falcon query now cites the memo (AC-4, step
5). Revoke by PATCHing `allowed_principals` back to `["group:deal-confidential"]` (step 6), then
mint the outsider again and re-ask the Falcon question → abstention again (step 7). The
`trace_id` in each query response links straight to its Langfuse trace.

### Database roles and RLS

Migrations run as the **owner** role (`POSTGRES_USER`); the application connects as `rag_app`,
a dedicated non-owner role that owns nothing and has no `BYPASSRLS`. `documents` and `chunks`
have `FORCE ROW LEVEL SECURITY` with a tenant policy keyed on the transaction-local
`app.tenant_id` setting (`set_config(..., true)` inside each request transaction). An unset
setting yields **zero rows, never an error** — the policy uses
`NULLIF(current_setting('app.tenant_id', true), '')::uuid` because Postgres keeps a defined
placeholder (`''`, not NULL) for custom GUCs after a transaction-local set reverts on a pooled
connection. RLS is the tenant-level backstop; the per-document ACL predicate lives in the
query's `WHERE` clause (see `app/acl.py`).

## Trade-offs and deliberate scope cuts

The governing rule (spec): this is a portfolio showcase — **demonstrability wins
over ops completeness** when they conflict, and everything runs near-free.
The load-bearing decisions, each with its reason and where the evidence lives:

| Decision | Why | Evidence / detail |
| -------- | --- | ----------------- |
| ACL predicate **inside** the retrieval SQL, never post-filter only | A post-filter can leak through ranking, pagination, or a future code path that forgets it; filtering before ranking makes the unauthorized set structurally unreachable | `app/acl.py`; hypothesis properties at the pure seam + API-seam tests; [Database roles and RLS](#database-roles-and-rls) |
| RLS as a **backstop**, not the primary filter | RLS is tenant-level; per-document ACLs are the finer grain. Two independent layers means an app query that forgets its filter still returns zero rows of other tenants | FORCE RLS + non-owner role + NULLIF-wrapped GUC (fail closed); direct-SQL seam tests |
| **Abstain** instead of guessing; every quote verified verbatim | In due diligence a wrong or leaked answer is a fiduciary failure, not a UX inconvenience. The cost is over-abstention on answerable items — measured, tracked, and attacked with the judge, never hidden | `abstention_rate` tracked per run; verifier tests (fabricated ids, altered quotes); [eval runner](#eval-runner-leak-gated-comparable-runs) |
| Hybrid retrieval (dense + keyword) fused with RRF | Financial documents are full of exact tokens — tickers, amounts, section numbers — that semantic-only retrieval loses | `app/retrieval.py`; fusion property tests |
| Local 7B + strict verbatim quotes, judge **calibrated, never gated** | Near-zero cost and offline reproducibility; a 7B judging its own output is noisy and self-lenient, so the judge–human agreement (0.839 claim-level) bounds how much faithfulness scores can be trusted | [Judge calibration](#eval-runner-leak-gated-comparable-runs), `eval/calibration-report.json` |
| Reranker implemented but kept **OFF** | Measured: the primary metric (hit rate@8) dropped 0.941 → 0.853 while citation accuracy rose — the cross-encoder loses gold documents at the top-k cut (likely 512 pair-token truncation). A defended negative result, not a missing feature | [Reranker experiment](#reranker-experiment-ticket-15), two comparable Langfuse runs |
| Word/punctuation token approximation, not BPE | tiktoken downloads encoding files at runtime — breaks the offline, deterministic test seam | [Parsing and chunking](#parsing-and-chunking) |
| PDF headings by font heuristic; HTML residual-text capture | No stored heading semantics in PDF; EDGAR HTML routinely carries bare `div`/`font` text that must not be silently dropped | [Parsing and chunking](#parsing-and-chunking) |
| SeaweedFS instead of MinIO | MinIO withdrew its public Docker images in 2026 (Hub deleted, quay 401); the S3 contract (aioboto3) is unchanged | [Quickstart](#quickstart-reviewer-path), spec amendment 1 |
| Langfuse v3 pinned; Redis/S3 reused under separate namespaces, dedicated ClickHouse + Postgres | Self-hosted observability at ~2.4 GiB idle; Langfuse state never touches the app database; v3 is the spec decision (comparable dataset runs) | [Tracing](#tracing-langfuse-v3) |
| Deterministic fake providers for tests + CI | The whole suite and both e2e smokes run free, fast, offline, GPU-less; real-model eval is a local scripted step with committed reports | [Development](#development), CI workflow |
| RS256 verify-only + mint-token CLI, no IdP container | The API never holds signing power; a real IdP's public key swaps in with zero code changes | [Identity setup](#identity-setup-demo-tokens) |
| Latency targets set **after** measurement | NFR-5: targets are empirical, never assumed | [Latency targets](#latency-targets-nfr-5) |

**Deliberate v1 scope cuts** (no FR/AC behind them; cutting them is a decision,
not an omission):

- **Query rewrite** — the keyword leg already covers the exact tokens financial
  questions hinge on; a rewrite step would add a second LLM call (latency, cost,
  a new failure mode) without an acceptance criterion to justify it.
- **Rate limiting** — Redis is queue-only in v1; the deployment is a single-tenant
  demo on a laptop, and throttling has no FR/AC. The upload path still bounds
  size (413) and type (415), and ingestion concurrency is semaphore-bounded so
  bulk load cannot overwhelm the model server.
- **Frontend** — the demo surface is Swagger plus a scripted transcript
  (`scripts/demo.py`); a UI would add build surface without demonstrating
  anything the transcript doesn't already show.
- **Billing, OCR for scanned images, model fine-tuning, an identity provider** —
  out of scope per spec; JWT verification only.
- **Hot-swapping the embedding dimension** — fixed per deployment (768);
  changing it means re-embedding + migration, not a config flip.
- **Production ops hardening beyond what is demonstrable** — migration runbooks,
  quota systems, multi-region: the governing trade-off rule spends the budget
  on demonstrable guarantees instead.

## Latency targets (NFR-5)

Targets are defined **from measured baselines, never assumed** (spec NFR-5).
Measured on the dev laptop (RTX 4060 8 GB, 32 GB RAM, Docker/WSL2, real Ollama
`qwen2.5:7b-instruct` + `nomic-embed-text`, 8192 serving context):

| Path | Measured baseline | Target (p95) | Margin |
| ---- | ----------------- | ------------ | ------ |
| Query, idle | **12.48 s** (ticket-15 reranker-off run, 53 items, from the runs' Langfuse traces) | **≤ 15 s** | ~1.2× the worse baseline |
| Query, during 320-doc bulk ingestion | **11.41 s** (ticket-16 AC-1 re-run, 278 query probes) | **≤ 15 s** | same target holds under load |
| Upload (`POST /v1/documents`, 202) | **2.45 s** (ticket-16 AC-1 re-run, 320 uploads at concurrency 8) | **≤ 3 s** | ~1.2× |

These are **p95 targets, not per-request ceilings**. The measured tail is
documented, not hidden: during the AC-1 re-run's first ~4 minutes (Ollama cold
start + peak embedding contention) 4 of 278 query probes (1.4%) exceeded the
probe's stricter 20 s per-request budget — two queries the server completed at
39–40 s (above the probe's then-30 s transport ceiling), one completed at
23.7 s, and one returned the designed 503 provider-error surface. After
warm-up the maximum query was 13.2 s (262 probes). The bulk probe's per-request
budgets (5 s cheap endpoints, 20 s query) remain the classification instrument
for re-runs; the p95 targets above are the acceptance numbers. Evidence:
`eval/ac1-bulk-ingest-report.json` (includes the server-side tail analysis
with request ids), [ACCEPTANCE.md](ACCEPTANCE.md).

## Development

Toolchain: [uv](https://docs.astral.sh/uv/) (environment + pinned `uv.lock`), ruff (lint +
format), mypy (strict, on `app/`). Python 3.12.

```bash
uv sync                          # create .venv from the lockfile
uv run ruff check .              # lint
uv run ruff format --check .     # format check
uv run mypy                      # typecheck (app/ only)
uv run pytest --cov=app --cov-report=term-missing   # tests + coverage gate
```

These are the commands CI runs (`.github/workflows/ci.yml`); CI additionally writes an XML
coverage report. Integration tests use
[testcontainers](https://testcontainers.com/) — a running Docker daemon is required locally
and in CI; CI never needs Ollama or a GPU (the deterministic `FakeEmbedder` and `FakeLLM` in
`app/providers.py` stand in for the model server; `PROVIDER_MODE=fake` selects them).

Test seams (fixed by the spec): HTTP API boundary via httpx ASGI transport against real
Postgres/Redis/SeaweedFS is primary; the ARQ job callable is invoked directly for worker-only
behavior; pure domain functions get unit/property tests; direct SQL is reserved for the RLS
backstop.

Logging: every line is structlog JSON. Request lines carry a `request_id` (also returned as
`X-Request-ID`) and the matching `trace_id`; worker job lines carry `job_id`, `tenant_id`,
`document_id`, and the attempt's `trace_id`. No document text or prompts are ever logged.

## Coverage ratchet

The CI coverage gate starts low and rises ticket by ticket so 85% at acceptance is not a cliff.
The gate lives in `pyproject.toml` (`[tool.coverage.report] fail_under`); each ticket raises it
as its tests land.

| Ticket | Scope                              | Gate |
| ------ | ---------------------------------- | ---- |
| 01     | walking skeleton                   | 50%  |
| 02     | identity + data foundation         | 60%  |
| 03     | upload tracer                      | 65%  |
| 04     | parsers + chunker                  | 70%  |
| 05     | embed + persist + retry            | 72%  |
| 06     | retrieval ACL + RRF                | 75%  |
| 07     | grounded answers                   | 78%  |
| 08     | live ACL grant/revoke              | 80%  |
| 09     | tracing (Langfuse)                 | 80%  |
| 10     | EDGAR scale                        | 82%  |
| 11     | corpus freeze + eval dataset       | 84%  |
| 12     | eval runner + leak gate            | 84%  |
| 13     | judge calibration                  | 84%  |
| 14     | demo walkthrough                   | 85%  |
| 15     | reranker experiment                | 85%  |
| 16     | acceptance polish (current)        | 85%  |

## License

MIT — see [LICENSE](LICENSE).