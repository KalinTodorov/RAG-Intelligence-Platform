# rag-dd-platform

[![CI](https://github.com/KalinTodorov/RAG-Intelligence-Platform/actions/workflows/ci.yml/badge.svg)](https://github.com/KalinTodorov/RAG-Intelligence-Platform/actions/workflows/ci.yml)

A multi-tenant RAG platform for investor due-diligence Q&A over real SEC filings.
Every answer is grounded in **authorized** documents with verbatim-verified citations —
or the system abstains instead of guessing. Access control is enforced inside the
retrieval SQL itself, with Postgres row-level security as a database-enforced backstop.
The entire stack runs locally at near-zero cost: local models via Ollama, self-hosted
observability, one Docker Compose command.

**Measured results** (53-item eval over a frozen 323-document corpus, real local models):
zero access-control leakage (hard gate) · retrieval hit-rate@8 **0.94** ·
476 automated tests, **97%** coverage · full design record and evidence in
[ENGINEERING.md](ENGINEERING.md) and [ACCEPTANCE.md](ACCEPTANCE.md).

## Architecture

One image, two entrypoints (api + worker). Five independent access-control layers:
the ACL predicate inside both retrieval SQL legs, forced RLS as the tenant backstop,
the ACL copied onto every chunk, only authorized chunks entering the prompt, and a
citation verifier that rejects any chunk outside the retrieved set.

```text
Swagger / scripts (demo, eval, bulk ingest)
  │  Bearer JWT — RS256 verify only (the API never signs)
  ▼
api (FastAPI)
  ├─ POST /v1/documents   validate → dedup → S3 → 202 + job
  ├─ POST /v1/query       embed → hybrid retrieval → RRF fuse → LLM
  │                       → citation verifier → answer | abstention + trace_id
  └─ PATCH /v1/documents/{id}/acl   admin only; document + ALL chunks, one txn
  │
  ├── PostgreSQL 16 + pgvector   documents/chunks; ACL predicate in the WHERE
  │     clause of BOTH retrieval legs; FORCE ROW LEVEL SECURITY backstop
  ├── Redis 7                  ARQ job queue
  ├── SeaweedFS (S3)           raw files, keyed tenant/document
  ▼
worker (same image, ARQ)
  fetch → parse → chunk → embed → atomic upsert (ACL copied onto every chunk)
  │
  ▼
Ollama (GPU)   qwen2.5:7b-instruct (generation) + nomic-embed-text (embeddings)

Langfuse v3 (self-hosted: web + worker + ClickHouse + Postgres)
  ◀── background span export — a slow or dead Langfuse never blocks a request
```

## Data pipeline

**Ingestion** (asynchronous): upload returns `202` with document + job ids; an ARQ
worker fetches the raw file from S3, parses it (PDF/HTML/DOCX/TXT), chunks it, embeds
the chunks via Ollama, and upserts them in one transaction with the document's ACL
copied onto every chunk. Transient failures retry with exponential backoff; progress
is observable at `GET /v1/jobs/{id}`. Per-tenant content-hash dedup reuses a document
only for callers already authorized for it.

**Query**: embed the question → hybrid retrieval (dense + keyword, the ACL predicate
inside both SQL legs) fused with Reciprocal Rank Fusion → the LLM generates a
structured answer from ONLY the authorized numbered chunks → every citation is
verified verbatim (fabricated chunk ids and altered quotes are dropped). Empty
retrieval or zero surviving citations produces an abstention with an explanation.

**Live ACL changes**: an admin `PATCH` updates the document and all its chunks in one
transaction — a grant or revoke applies to the very next query, no re-ingestion.

**Scale**: a rate-capped SEC EDGAR downloader (`scripts/download_edgar.py`) acquires
320 real 10-K filings; `scripts/bulk_ingest.py` ingests them through the normal upload
path while probing that queries keep answering (measured: 320/320 ready, query p95
11.4 s throughout the run).

## API

All `/v1` routes require a Bearer JWT (RS256, verification only — a real IdP's public
key swaps in with zero code changes).

| Endpoint | Purpose |
| -------- | ------- |
| `POST /v1/documents` | multipart upload → `202` + document/job ids (`visibility=restricted` requires `allowed_principals`) |
| `GET /v1/documents` | list the caller's authorized documents (ACL-filtered) |
| `GET /v1/jobs/{id}` | ingestion job status (tenant + document-visibility checked) |
| `POST /v1/query` | `{question, document_ids?}` → cited answer or abstention + `trace_id` |
| `PATCH /v1/documents/{id}/acl` | admin only: grant/revoke access, effective next query |
| `GET /healthz` · `GET /readyz` | liveness · readiness (DB + Redis + S3) |

Interactive docs at `http://localhost:8000/docs`. Every response carries a
`trace_id` that links straight to its Langfuse trace.

## Quickstart

Prerequisites: Docker with Compose v2 (GPU optional but recommended), and
[uv](https://docs.astral.sh/uv/) for the demo scripts.

```bash
docker compose up --build -d           # first start downloads ~5 GB of models
uv sync
cp .env.example .env                   # Windows: copy .env.example .env
uv run python scripts/setup_keys.py    # demo RS256 keypair; JWT_PUBLIC_KEY -> .env
docker compose up -d                   # restart so the api picks up the key
uv run python scripts/seed.py          # two demo tenants, five personas
uv run python scripts/demo.py          # the whole security story, one command
```

No NVIDIA GPU? Add `-f docker-compose.cpu.yml` to the compose commands.

### What the demo shows

`scripts/demo.py` ingests the 12 committed fixtures (real filing excerpts + synthetic
restricted memos — no EDGAR download needed) and prints a readable transcript:

1. **Tenant A member** asks about Apple's reportable segments → **cited answer**.
2. **Restricted-file outsider** asks the Project Falcon price → **abstention**.
3. **Tenant B user** asks the same Apple question → **nothing** (tenant isolation).
4. **Admin** grants the outsider's group access to the memo (`PATCH .../acl`).
5. The **same outsider** asks again → **cited answer from the memo**, verbatim quote.
6. Admin revokes → the outsider's next query **abstains again**.

Every step prints its Langfuse trace link. Open `http://localhost:3000`
(`demo@rag-dd.local` / `local-dev-password`) and inspect the full span tree of any
query: auth, embed, both retrieval legs, fusion, generation, verification.

The same path works by hand: mint a persona token
(`uv run python scripts/mint_token.py --persona member-a`), paste it into Swagger's
**Authorize** dialog, and call the endpoints. The demo doubles as the CI end-to-end
smoke test on deterministic fake providers.

## Evaluation

A leak-gated eval runner (`scripts/run_eval.py`) drives the real query path over the
frozen corpus with a human-approved 53-item dataset (answerable, ACL-negative, and
unanswerable items across five personas). It measures retrieval hit-rate, citation
accuracy, and abstention correctness, and scores faithfulness with an LLM-as-a-judge
calibrated against human labels (0.839 claim-level agreement). **Any ACL leak fails
the run regardless of every other score.** Every run is a comparable Langfuse dataset
run pinned by dataset + config hashes, with approved regression floors.

The framework also drove a real architecture decision: an ONNX cross-encoder reranker
was implemented, A/B-tested, and **kept off** — it raised citation accuracy but dropped
the primary hit-rate metric 0.94 → 0.85. Details, run reports, and the approval record:
[eval/README.md](eval/README.md), [ENGINEERING.md](ENGINEERING.md).

## Design decisions and scope

The governing rule: this is a portfolio showcase — demonstrability wins over ops
completeness, and everything runs near-free. Load-bearing decisions: ACL inside the
retrieval SQL (never post-filter only) · RLS as a fail-closed backstop · abstain rather
than guess · hybrid retrieval for exact financial tokens · local 7B models ·
verify-only RS256 auth · deterministic fake providers so CI needs no GPU.

Deliberate v1 cuts (decisions, not omissions): query rewrite, rate limiting, frontend,
identity provider, billing, OCR, fine-tuning, embedding-dimension hot-swap. Each cut
and trade-off is defended with its reason in [ENGINEERING.md](ENGINEERING.md).

## Development

Python 3.12 · uv (pinned lockfile) · ruff · mypy strict · pytest + testcontainers.

```bash
uv sync
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest --cov=app --cov-report=term-missing
```

CI (GitHub Actions) runs lint → typecheck → eval/demo smoke → the full suite with an
85% coverage gate — free, fast, and GPU-less via deterministic fake providers;
real-model eval runs locally with committed reports. 476 tests, 97% measured coverage.

## License

MIT — see [LICENSE](LICENSE).
