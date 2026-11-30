# Acceptance report — ticket 16 (definition of done, re-verified)

Spec of record: [`specs/rag-dd-platform-v1.md`](specs/rag-dd-platform-v1.md) (v1.3).
Each acceptance criterion below is re-verified for ticket 16 with recorded
evidence — not carried over on trust from earlier tickets. Sections marked
PENDING are the remaining live re-verifications, completed in the final
evidence commit of the ticket. Test evidence is reproducible with
`uv run pytest` (the CI commands); live evidence was captured on the dev
laptop (RTX 4060 8 GB, 32 GB RAM, Docker/WSL2, real Ollama providers) against
the compose stack.

Verification date: 2026-11-27. Commits: `026196a` (query probe + proof
stack), `c48b8bc` (AC-1 evidence + docs), `17d90a1f` (review fixes +
AC-4/7/9 live evidence); the official acceptance eval run executed at
`17d90a1f` with a clean tree, and the final evidence commit carries this
report, the run report, and the README/ticket updates.

## Acceptance criteria

### AC-1 — 300+ document bulk ingestion without blocking API requests

**Re-verified through the QUERY PATH** (ticket 10's probe could only use
list/jobs/healthz; the query path is the actual user-facing guarantee).

Method: upload dedup reuses already-ready documents *without* re-ingesting, so
an honest re-run needs genuinely new documents. A disposable isolated compose
project (`docker-compose.ac1.yml`, committed) was started with fresh volumes
and alternate host ports (api `:8001`), sharing the main stack's Ollama and
running without Langfuse. The frozen main-stack corpus, eval evidence, and
Langfuse runs were untouched. After seeding tenants and ingesting the 12
committed fixtures, `scripts/bulk_ingest.py --api http://localhost:8001`
uploaded all 320 EDGAR filings through the normal upload path while TWO probe
tasks ran concurrently with the whole ingestion:

- cheap probes: `GET /healthz`, `GET /v1/documents`, `GET /v1/jobs/{id}` every
  0.5 s (5 s blocked budget, as in ticket 10);
- **query probe**: `POST /v1/query` (the approved `ans-aapl-fy24-segments`
  item as member-a), one in flight at a time, judged against a 20 s budget
  (~1.6× the measured idle query p95 of 12.48 s).

**Result (2026-11-27, git `026196a`): re-verified, with a documented
per-request deviation on the query surface.** The spec's AC-1 wording is
"without blocking API requests". The original probe surface
(healthz/list/jobs) never blocked: 12,566 probes, 0 blocked. The extended
query surface held its idle-range p95 throughout, but 4 of 278 probes (1.4%)
deviated per-request during cold start — including one genuine 503 — and the
script exited non-zero on its strict per-request budget. This report does
**not** claim an unqualified "0 blocked" for the query path: the deviation is
recorded below with server-side request ids and true durations. (NFR-5's p95
latency targets are a separate criterion; both hold — see NFR-5.)

- **320/320 documents ready, 0 failed** (311 genuinely ingested + 9 dedup
  reuses); wall clock 2688 s (~45 min), upload phase 56 s.
- **12,566 cheap probes, 0 blocked** — healthz p95 47 ms, list p95 187 ms,
  jobs p95 125 ms (ticket 10's probe surface, same 5 s budget).
- **278 query probes: 275 answered with citations, 0 abstentions** — query
  p50 8.58 s / **p95 11.41 s**, holding the idle-range p95 (12.48 s) throughout
  the ingestion. Upload p95 2.45 s (n=320).
- **4 tail probes (1.4%) exceeded the provisional 20 s per-request budget,
  all in the first ~4 minutes** (Ollama cold start + peak embed contention):
  two queries completed server-side at 39.2/40.2 s but exceeded the probe's
  then-30 s transport ceiling; one completed at 23.7 s; one returned the
  designed 503 provider-error surface. After warm-up: max 13.2 s over 262
  queries. The query path was never structurally starved — no queue collapse,
  no sustained degradation; the cheap surface never blocked at all.
- Instrument fixes from this run's findings: transport ceiling now budget +
  30 s; reports persist `blocked_records`. The four events are recorded with
  request ids and true server durations in the committed report's
  `server_side_tail_analysis`.

Evidence: `eval/ac1-bulk-ingest-report.json` (distilled from
`data/edgar/ac1-bulk-ingest-report.json`; raw per-probe records stay
git-ignored with the corpus). Method + reproduction: `eval/README.md`
"AC-1 re-verification". NFR-5 targets derived from these measurements:
[ENGINEERING.md "Latency targets"](ENGINEERING.md#latency-targets-nfr-5).

### AC-2 — acl_leak_rate = 0 on the full eval run

**Re-verified live (2026-11-27): official acceptance run
`eval-v1-17d90a1f-bd56144f-20261127T221250Z` — PASS** (882.55 s), git
`17d90a1f` clean (`git_dirty: false`), over the frozen 323-document corpus,
53 items, real Ollama providers + judge, `top_k=8`, 8192 serving context:

| Metric | Value | Floor |
| ------ | ----- | ----- |
| `acl_leak_rate` (hard gate) | **0.0** | = 0 |
| `retrieval_hit_rate@8` | 0.941 | ≥ 0.85 |
| `citation_accuracy` | 0.500 | ≥ 0.40 |
| `abstention_correctness` | 0.679 | ≥ 0.60 |
| `abstention_rate` (tracked) | 0.566 | never gated |
| `faithfulness` (tracked) | 0.783 (23 judged) | never gated |

Zero gate violations, zero threshold violations. Report:
`eval/runs/eval-v1-17d90a1f-bd56144f-20261127T221250Z.json`;
[Langfuse run](http://localhost:3000/project/rag-dd-platform/datasets/rag-dd-eval/runs/eval-v1-17d90a1f-bd56144f-20261127T221250Z).
The gate is also proven to bite in CI by a deliberately leaky configuration
(`tests/test_evalrun.py`, both the citation and retrieval-only paths).

### AC-3 — tenant isolation with RLS and with the SQL predicate alone

Re-verified by the full suite (seam 4 + seam 1):

- `tests/test_rls_backstop.py` — direct SQL as the non-owner app role: unset
  tenant setting → zero rows without error; a query omitting the tenant filter
  returns only the setting tenant; a reused pooled connection after the
  transaction-local set reverts fails closed (the NULLIF refinement);
  explicit cross-tenant filter returns nothing; the app role cannot bypass
  RLS; WITH CHECK rejects cross-tenant inserts; chunks carry the same
  backstop.
- `tests/test_retrieval_acl.py::test_cross_tenant_predicate_alone_holds_without_rls`
  — isolation with the SQL predicate ALONE (RLS disabled).
- `tests/test_retrieval_acl.py::test_retrieval_shaped_query_without_tenant_filter_is_backstopped_by_rls`
  — the RLS backstop under a retrieval-shaped query.
- `tests/test_acl_predicate.py` + `tests/test_retrieval_properties.py` —
  hypothesis properties: no unauthorized chunk id ever returned for random
  principals/documents.

### AC-4 — ACL change effective on the very next query

**Re-verified live (2026-11-27, after the AC-7 restart): `scripts/demo.py`
PASS.** The full narrative ran against the real Ollama stack: member-a cited
answer; outsider abstention on the ACL-negative Falcon question; tenant B
empty; admin-a grant of `group:research` → the same outsider's very next
query cites the memo verbatim ("42.50 USD per share"); revoke back to
`group:deal-confidential` → abstention again; freeze restored (the demo
asserts it). Fresh trace ids from this re-run:

- grant-flip query (AC-4): `9524f92377e846e888331665cebf1a5a`
- post-revoke abstention: `b0faef0e55124783b775895722cd4176`
  (both under `http://localhost:3000/project/rag-dd-platform/traces/`)

Suite: `tests/test_acl_patch_api.py` (admin-only, atomic document+chunks
update, next-query effect, member 403). Transcript excerpt: README "Demo
walkthrough".

### AC-5 — verifier rejects fabricated ids and altered quotes

Re-verified by the full suite:

- `tests/test_generation.py` — fabricated chunk id rejected; altered quote
  rejected; case-sensitive matching; whitespace collapsed on both sides;
  whitespace-only quote rejected; mixed claims keep only verifiable pairs;
  hypothesis property `test_verifier_never_returns_unauthorized_or_nonverbatim_citations`.
- `tests/test_query_api.py` — the same rejections end-to-end through the API
  (`test_fabricated_chunk_id_from_llm_is_rejected_end_to_end`,
  `test_altered_quote_from_llm_is_rejected_end_to_end`); zero surviving
  citations → abstention, never a guess.

### AC-6 — comparable tagged Langfuse runs

**Re-verified live (2026-11-27).** The acceptance run
`eval-v1-17d90a1f-bd56144f-20261127T221250Z` carries git SHA `17d90a1f`
(`git_dirty: false`) + config hash `bd56144f` + dataset SHA-256 `32ac8ca3…`
+ manifest SHA-256 `2556cce2…` in its Langfuse run metadata — **byte-identical
dataset, manifest, and config hashes to the ticket-13 and ticket-15 OFF runs**
(verified programmatically against the committed reports), so all three are
comparable. Recording verified in ClickHouse
(`.scratch/check_run_recording.py`): **53 run items**, per-item scores on the
app's own query traces, and **exactly one run-level score per metric** (6) —
the REST read API never lists trace-less scores, so ClickHouse is the source
of truth (`eval/README.md`). Comparability machinery re-verified by
`tests/test_evalrun.py` (config hash fields, fingerprint stability).

### AC-7 — full compose stack (incl. Langfuse) with one command; readyz healthy

**Re-verified live (2026-11-27):** `docker compose down` followed by
`docker compose up --build -d` recreated the whole main stack from the
committed code — all 10 long-running services came up healthy (api, worker,
postgres, redis, seaweedfs, ollama, langfuse-web, langfuse-worker,
langfuse-clickhouse, langfuse-postgres) and the one-shots (migrate,
ollama-init, langfuse-s3-init) exited successfully; models and Langfuse state
persisted in their volumes (no re-download). Then:

- `GET /readyz` → 200 `{"status":"ok","checks":{"database":"ok","redis":"ok","object_store":"ok"}}`
- `GET /healthz` → 200 `{"status":"ok"}`

Suite: `tests/test_readiness_integration.py` (real dependencies via
testcontainers).

### AC-8 — coverage gate (85%, configurable), CI green

- Gate: `pyproject.toml [tool.coverage.report] fail_under = 85` (configurable);
  CI runs `pytest --cov=app --cov-report=term-missing --cov-report=xml`
  (`.github/workflows/ci.yml`).
- Full suite at the final code commit `17d90a1f` (after the two-axis review
  fixes): **476 passed, 97.49%** (gate 85); mypy strict + ruff green.
- CI stages: lint → typecheck → eval-smoke (eval + demo smokes on fakes) →
  testcontainers integration + coverage. **Remote CI green end-to-end** at
  the pushed evidence commit `2a4b706` (2026-11-27): all four jobs
  (lint, typecheck, eval-smoke, test) completed `success` —
  [Actions run 46077342666](https://github.com/KalinTodorov/RAG-Intelligence-Platform/actions/runs/46077342666).

### AC-9 — JSON log hygiene (request_id, no document text)

Re-verified by the full suite:

- `tests/test_tracing.py::test_log_hygiene_json_ids_and_no_document_text` —
  every line structlog JSON with request_id/trace_id (+tenant_id once
  authenticated); document text and raw prompts never logged.
- `tests/test_tracing.py::test_auth_and_embed_query_spans_carry_id_count_payloads`
  — span payloads ids/counts/model names only.
- `tests/test_request_logging.py` — request lines JSON with request_id, failed
  requests included; `tests/test_documents_api.py::test_request_logs_carry_tenant_id_only_when_authenticated`.
- **Live (2026-11-27): `scripts/verify_tracing.py` OK** — a fresh proof memo
  ingested through the real worker and a query asked; both returned trace ids
  resolve to real Langfuse traces with all required spans: query (FR-17)
  `auth, retrieve_dense, retrieve_keyword, fuse, generate, verify` on trace
  `7b28d3d6408d459ebc8233c192820cce`; ingest (FR-18) `parse, chunk, embed,
  upsert` on trace `49295dcfbba5492e92ad0396255030c9`. The proof memo was
  removed afterwards (`.scratch/cleanup_proof_docs.py --apply`) and the live
  corpus re-checked: exactly the frozen 323 documents, 0 outside the freeze.

## Non-functional requirements

### NFR-2 — non-root containers with health checks

Verified live (`docker inspect` on every running container, both projects):
api/worker `app` (uid 10001, Dockerfile `USER app`), postgres `postgres`,
redis `redis`, seaweedfs `1000:1000`, ollama `1000:1000`, langfuse-web
`nextjs`, langfuse-worker `expressjs`, langfuse-clickhouse `101:101`,
langfuse-postgres `postgres`. Health checks in compose for every long-running
service; api/worker healthchecks hit `/healthz` / `arq --check`.

### NFR-3 — environment-only configuration, pinned lockfile, no secrets in code

- `app/config.py` — pydantic-settings, env-only (`.env` is a shell-style env
  file, git-ignored; `.env.example` committed with local-demo defaults).
- `git check-ignore`: `.env`, `keys/jwt_private.pem`, `data/edgar/` ignored;
  `uv.lock`, `.env.example`, `LICENSE` tracked. Compose secrets are documented
  local-demo defaults, overridable via env.
- `uv sync --frozen` in CI and the Dockerfile; image pins
  (`pgvector 0.8.0-pg16`, `redis 7.4-alpine`, `seaweedfs 4.55`,
  `ollama 0.40.18`, `langfuse 3.227.1`, `clickhouse 26.3.62.3`,
  `postgres 17.12-alpine`); model artifacts SHA-256-pinned by the download
  scripts.

### NFR-4 — near-zero cost, fully local stack

No paid APIs or services anywhere: Ollama local models (GPU), self-hosted
Langfuse v3, committed fixtures for an instant offline demo, deterministic
fake providers so CI never needs Ollama/GPU. Idle footprint ≈ 8.8 GiB
(measured, README "Tracing"). The whole reviewer path runs on one laptop.
(Reading note: the consolidated spec carries the cost/locality constraint as
the governing trade-off rule and user stories 47–53; the ticket's NFR-4 label
maps to it.)

### NFR-5 — latency targets defined from measured baseline

Defined from the measured baselines (never assumed), on the dev laptop with
real Ollama providers:

| Path | Measured baseline | Target (p95) |
| ---- | ----------------- | ------------ |
| Query, idle | 12.48 s (ticket-15 off run, 53 items, Langfuse traces) | **≤ 15 s** |
| Query, during 320-doc ingestion | 11.41 s (ticket-16 AC-1 re-run, 278 probes) | **≤ 15 s** |
| Upload (202) | 2.45 s (ticket-16 AC-1 re-run, 320 uploads) | **≤ 3 s** |

p95 targets, not per-request ceilings; the measured cold-start tail (4/278
probes over the 20 s per-request budget, server max 40.2 s, post-warmup max
13.2 s) is documented in AC-1 above and in README "Latency targets (NFR-5)".

## Ticket-board checklist (ticket 16)

- [x] Coverage gate at 85% (configurable); full suite green locally AND
      remote CI green end-to-end at `2a4b706` (AC-8, run 46077342666)
- [x] AC-1 re-verified: query-path probe during 300+ document ingestion
      (cheap surface 0 blocked; query surface met at p95; 4 cold-start
      per-request deviations documented, incl. one 503 — not an unqualified
      "0 blocked" claim)
- [x] AC-2…AC-7, AC-9 re-verified with recorded evidence
- [x] Query p95 / upload p95 targets defined from measured baseline (NFR-5)
- [x] README: architecture diagram, trade-offs, scope cuts, demo transcript,
      eval results + run links, judge agreement
- [x] Full compose stack starts with one command; readyz healthy (AC-7)
- [x] Non-root containers, env-only secrets, pinned lockfile (NFR-2, NFR-3)
- [x] Spec filable as a GitHub issue once gh/token exist (tracker fallback
      noted in the spec's publication note; repo exists, gh absent)
