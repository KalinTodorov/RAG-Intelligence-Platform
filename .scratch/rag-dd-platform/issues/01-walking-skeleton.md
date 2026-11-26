# 01 — Walking skeleton: compose up, healthy stack, CI ratchet start

Spec of record: `specs/rag-dd-platform-v1.md` (FR-18, FR-19, NFR-2, NFR-3, AC-7 partial).

**What to build:** A reviewer runs one docker compose command and the platform's core services start: API, worker (stub entrypoint, same image), PostgreSQL 16 + pgvector >= 0.8, Redis 7, MinIO, and Ollama with an init step that pulls qwen2.5:7b-instruct and nomic-embed-text. The API answers liveness and readiness; readiness reports database, Redis, and object store reachability. Every log line is structlog JSON carrying a request_id. The repo is a uv project with a pinned lockfile, ruff + mypy configured, containers run as non-root, git is initialized with an MIT license, and a GitHub Actions workflow runs lint, typecheck, and tests with a LOW initial coverage gate. The ratchet plan (gate rises ticket by ticket to 85% at acceptance) is documented so 85% is never a cliff. Langfuse is deliberately NOT in this ticket (lands with tracing).

**Blocked by:** None — can start immediately.

**Status:** done (2026-11-26)

- [x] `docker compose up` starts api, worker, postgres (pgvector), redis, minio, ollama; model-pull init completes
- [x] `/healthz` returns liveness; `/readyz` checks DB, Redis, and MinIO and reports unhealthy when any is down
- [x] All containers run as non-root; configuration comes only from environment variables
- [x] Every log line is JSON via structlog with request_id; no document text anywhere in logs
- [x] uv lockfile pins dependencies; ruff and mypy run clean on the skeleton
- [x] Git repo initialized, MIT license, CI workflow runs lint/typecheck/test with a low initial coverage gate and a documented ratchet plan
- [x] Same CI commands run locally

**Implementation notes (2026-11-26):**
- Object store is SeaweedFS, not MinIO: MinIO withdrew its public images (Docker Hub repos
  deleted, quay.io 401). User-approved; spec amended to v1.2. S3 contract via aioboto3 unchanged.
- Verified locally: full compose stack healthy (api, worker, postgres, redis, seaweedfs, ollama),
  ollama-init exited 0 with qwen2.5:7b-instruct (4.7 GB) + nomic-embed-text (274 MB) pulled;
  embed smoke test returns 768 dims. GPU reservation works (RTX 4060 via CUDA). All containers
  non-root (uids 10001/999/999/1000/1000). Ollama's model volume mounts at /tmp (1777) so the
  non-root server can write without a root init container.
- `/readyz` per-check 503 behavior tested with testcontainers; pgvector 0.8.0 confirmed;
  JSON logs with request_id incl. failure path; worker healthcheck via `arq --check`.
- Tests: 10 passing, 98% line coverage (gate starts at 50%, ratchet table in README).
- CI workflow defined; first GitHub Actions run happens when the repo is pushed to GitHub.
- Commits: b6802b9 (skeleton), afbcd2a (review fixes), 00921cc (Ollama volume fix).