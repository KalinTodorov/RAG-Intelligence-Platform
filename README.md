# rag-dd-platform

Multi-tenant RAG due-diligence Q&A backend. Answers are grounded in authorized documents with
verified citations; access control is enforced inside the retrieval SQL itself, with Postgres
row-level security as a database-enforced backstop. The whole stack runs locally at near-zero
cost: local models via Ollama, self-hosted observability, committed fixture documents.

Spec of record: [`specs/rag-dd-platform-v1.md`](specs/rag-dd-platform-v1.md).
Ticket board: [`.scratch/rag-dd-platform/issues/`](.scratch/rag-dd-platform/issues/).

**Status:** walking skeleton (ticket 01). Ingestion, retrieval, generation, and evaluation land
in subsequent tickets.

## Quickstart (reviewer path)

Prerequisites: Docker with Compose v2 (GPU optional but recommended for Ollama).

```bash
docker compose up --build
```

This starts:

| Service    | Image                          | Purpose                                    |
| ---------- | ------------------------------ | ------------------------------------------ |
| `api`      | built from this repo           | FastAPI service (`:8000`)                  |
| `worker`   | same image, ARQ entrypoint     | ingestion worker (stub at this ticket)     |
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
`X-Request-ID`); startup and worker lines are context-free until ingestion jobs land
(ticket 03+), when job lines will carry job context. No document text or prompts are ever
logged.

## Coverage ratchet

The CI coverage gate starts low and rises ticket by ticket so 85% at acceptance is not a cliff.
The gate lives in `pyproject.toml` (`[tool.coverage.report] fail_under`); each ticket raises it
as its tests land.

| Ticket | Scope                              | Gate |
| ------ | ---------------------------------- | ---- |
| 01     | walking skeleton (this ticket)     | 50%  |
| 02     | identity + data foundation         | 60%  |
| 03     | upload tracer                      | 65%  |
| 04     | parsers + chunker                  | 70%  |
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