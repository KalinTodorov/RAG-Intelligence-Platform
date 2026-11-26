# rag-dd-platform

Multi-tenant RAG due-diligence Q&A backend. Answers are grounded in authorized documents with
verified citations; access control is enforced inside the retrieval SQL itself, with Postgres
row-level security as a database-enforced backstop. The whole stack runs locally at near-zero
cost: local models via Ollama, self-hosted observability, committed fixture documents.

Spec of record: [`specs/rag-dd-platform-v1.md`](specs/rag-dd-platform-v1.md).
Ticket board: [`.scratch/rag-dd-platform/issues/`](.scratch/rag-dd-platform/issues/).

**Status:** upload tracer (ticket 03). `POST /v1/documents` accepts multipart uploads
(202 + document/job ids, no inline parsing), stores the raw file in the object store keyed by
tenant + document id, and enqueues an ARQ job; the worker runs a stub lifecycle
pending → processing → ready, observable via `GET /v1/jobs/{id}` (tenant + document-visibility
checked — the jobs table has no RLS). Per-tenant SHA-256 dedup reuses a document only for
authorized callers; unauthorized duplicates get a generic 409 and uploads never widen an ACL.
Real parsing/chunking/embedding, retrieval, generation, and evaluation land in subsequent tickets.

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
| `worker`   | same image, ARQ entrypoint     | ingestion worker (stub pipeline until tickets 04–05) |
| `postgres` | `pgvector/pgvector:0.8.0-pg16` | PostgreSQL 16 + pgvector 0.8               |
| `redis`    | `redis:7.4-alpine`             | ARQ job queue                              |
| `seaweedfs` | `chrislusf/seaweedfs:4.55`    | S3-compatible object store (`:8333`)       |
| `ollama`   | `ollama/ollama:0.40.18`        | local model server (`:11434`, GPU)         |
| `ollama-init` | same Ollama image           | one-shot pull of `qwen2.5:7b-instruct` and `nomic-embed-text` |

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
requires a comma-separated `allowed_principals` list), and poll `GET /v1/jobs/{job_id}`.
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
with `uv run python scripts/make_parser_fixtures.py`.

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
and in CI; CI never needs Ollama or a GPU (deterministic fake providers land with the provider
ticket).

Test seams (fixed by the spec): HTTP API boundary via httpx ASGI transport against real
Postgres/Redis/SeaweedFS is primary; the ARQ job callable is invoked directly for worker-only
behavior; pure domain functions get unit/property tests; direct SQL is reserved for the RLS
backstop.

Logging: every line is structlog JSON. Request lines carry a `request_id` (also returned as
`X-Request-ID`); worker job lines carry `job_id`, `tenant_id`, and `document_id`. No document
text or prompts are ever logged.

## Coverage ratchet

The CI coverage gate starts low and rises ticket by ticket so 85% at acceptance is not a cliff.
The gate lives in `pyproject.toml` (`[tool.coverage.report] fail_under`); each ticket raises it
as its tests land.

| Ticket | Scope                              | Gate |
| ------ | ---------------------------------- | ---- |
| 01     | walking skeleton                   | 50%  |
| 02     | identity + data foundation         | 60%  |
| 03     | upload tracer                      | 65%  |
| 04     | parsers + chunker (current)        | 70%  |
| 05     | embed + persist + retry            | 72%  |
| 06     | retrieval ACL + RRF                | 75%  |
| 07     | grounded answers                   | 78%  |
| 08     | live ACL grant/revoke              | 80%  |
| 09     | tracing (Langfuse)                 | 80%  |
| 10     | EDGAR scale                        | 82%  |
| 11–13  | corpus freeze + eval harness       | 84%  |
| 14     | demo walkthrough                   | 85%  |
| 15     | reranker experiment                | 85%  |
| 16     | acceptance polish                  | 85%  |

## License

MIT — see [LICENSE](LICENSE).