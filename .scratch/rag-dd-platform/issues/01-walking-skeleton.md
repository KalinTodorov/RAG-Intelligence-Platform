# 01 — Walking skeleton: compose up, healthy stack, CI ratchet start

Spec of record: `specs/rag-dd-platform-v1.md` (FR-18, FR-19, NFR-2, NFR-3, AC-7 partial).

**What to build:** A reviewer runs one docker compose command and the platform's core services start: API, worker (stub entrypoint, same image), PostgreSQL 16 + pgvector >= 0.8, Redis 7, MinIO, and Ollama with an init step that pulls qwen2.5:7b-instruct and nomic-embed-text. The API answers liveness and readiness; readiness reports database, Redis, and object store reachability. Every log line is structlog JSON carrying a request_id. The repo is a uv project with a pinned lockfile, ruff + mypy configured, containers run as non-root, git is initialized with an MIT license, and a GitHub Actions workflow runs lint, typecheck, and tests with a LOW initial coverage gate. The ratchet plan (gate rises ticket by ticket to 85% at acceptance) is documented so 85% is never a cliff. Langfuse is deliberately NOT in this ticket (lands with tracing).

**Blocked by:** None — can start immediately.

**Status:** ready-for-agent

- [ ] `docker compose up` starts api, worker, postgres (pgvector), redis, minio, ollama; model-pull init completes
- [ ] `/healthz` returns liveness; `/readyz` checks DB, Redis, and MinIO and reports unhealthy when any is down
- [ ] All containers run as non-root; configuration comes only from environment variables
- [ ] Every log line is JSON via structlog with request_id; no document text anywhere in logs
- [ ] uv lockfile pins dependencies; ruff and mypy run clean on the skeleton
- [ ] Git repo initialized, MIT license, CI workflow runs lint/typecheck/test with a low initial coverage gate and a documented ratchet plan
- [ ] Same CI commands run locally