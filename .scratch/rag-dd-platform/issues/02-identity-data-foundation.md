# 02 — Identity and data foundation: a minted token opens a tenant-scoped door

Spec of record: `specs/rag-dd-platform-v1.md` (FR-1, FR-2, FR-4, amendments 1/2/5, AC-3).

**What to build:** The full migrated schema exists (tenants, documents, chunks, ingestion_jobs) with vector(768), the chunk upsert key unique (document_id, ordinal), per-tenant content-hash uniqueness, and hardened RLS: policy expression current_setting('app.tenant_id', true)::uuid (missing-ok, fail closed), FORCE ROW LEVEL SECURITY, WITH CHECK on policies, app connects as a dedicated non-owner role, migrations run as owner. FIRST test written: the per-transaction tenant-setting seam on pooled async connections — set_config(..., true) is a no-op outside a transaction, so prove the setting applies inside the transaction and reverts after, on a reused pool connection. RS256 JWT verification builds the caller's principal set (user:<sub> + group:<g>); a setup script generates the keypair (private key git-ignored), a mint-token CLI issues demo JWTs, and a seed script creates two tenants and five personas (A admin, A member, restricted insider, restricted outsider, B user). A narrow GET /v1/documents list endpoint proves the chain end-to-end: 401 without a valid token, and with one, returns only documents the caller's principals authorize — RLS is tenant-only, so the endpoint MUST also apply the per-document ACL predicate or members would see restricted titles.

**Blocked by:** 01 — Walking skeleton.

**Status:** done (2026-11-26)

- [x] Tenant-setting seam test written first and passing on pooled async connections (applies in-transaction, reverts after)
- [x] Migrations create the full schema with vector(768), upsert key, hash uniqueness, hardened RLS (missing-ok, FORCE, WITH CHECK, non-owner app role)
- [x] SQL-seam tests: unset tenant setting returns zero rows (no error); a query omitting the tenant filter returns nothing under the app role; owner bypass impossible for the app role
- [x] Missing/invalid JWT returns 401; principal set equals user:<sub> plus group:<g> per claim
- [x] Keypair setup, mint-token CLI, and seed produce working tokens for all five personas across two tenants
- [x] GET /v1/documents applies tenant scope AND the per-document ACL predicate: outsider never sees restricted titles; tenant B sees nothing of tenant A
- [x] Coverage gate ratcheted per the plan

**Implementation notes (2026-11-26):**
- Spec refinement (v1.3): the FIRST test caught that after a transaction-local
  `set_config` reverts, Postgres keeps a defined placeholder for the custom GUC, so
  `current_setting('app.tenant_id', true)` reads `''` (not NULL) on a reused pooled
  connection. The amendment's literal `::uuid` cast would ERROR there; the policy uses
  `NULLIF(current_setting('app.tenant_id', true), '')::uuid` — same fail-closed intent,
  both unset representations yield zero rows. Regression-tested
  (`test_reused_pool_connection_after_tenant_transaction_fails_closed`).
- Roles: migrations/bootstrap/seed run as owner (`MIGRATION_DATABASE_URL`); the app connects
  as `rag_app` (non-owner, no BYPASSRLS). Compose gained a one-shot `migrate` service
  (`python -m app.db.bootstrap && alembic upgrade head`); api/worker gate on its success.
  Bootstrap also upgrades pre-existing ticket-01 volumes (creates the role if missing).
- Coverage tooling: `concurrency = ["greenlet"]` in pyproject — without it the tracer
  misattributes lines across SQLAlchemy's greenlet bridge (phantom misses in handlers).
- Request logs now carry `tenant_id` for authenticated requests via request scope state
  (BaseHTTPMiddleware contextvars do not propagate back from the endpoint task).
- Settings reads `.env` (the same env-var file compose reads) so host-side scripts work;
  containers still get real env vars. `MIGRATION_DATABASE_URL` documented in .env.example.
- Verified live: full compose stack healthy, migrate exit 0, readyz ok, 401 without token,
  all five personas minted and scoped correctly against owner-inserted demo documents
  (insider sees the restricted memo; outsider/admin/member do not; tenant B isolated).
- Tests: 55 passing, 96% line coverage (gate ratcheted 50 → 60 per README plan).
  /code-review (Standards + Spec axes) ran; findings addressed: dead constants removed,
  keypair helper deduplicated, test order-independence proven in both orders, seam-4
  justifications documented, owner-URL fallback now warns.