# 02 — Identity and data foundation: a minted token opens a tenant-scoped door

Spec of record: `specs/rag-dd-platform-v1.md` (FR-1, FR-2, FR-4, amendments 1/2/5, AC-3).

**What to build:** The full migrated schema exists (tenants, documents, chunks, ingestion_jobs) with vector(768), the chunk upsert key unique (document_id, ordinal), per-tenant content-hash uniqueness, and hardened RLS: policy expression current_setting('app.tenant_id', true)::uuid (missing-ok, fail closed), FORCE ROW LEVEL SECURITY, WITH CHECK on policies, app connects as a dedicated non-owner role, migrations run as owner. FIRST test written: the per-transaction tenant-setting seam on pooled async connections — set_config(..., true) is a no-op outside a transaction, so prove the setting applies inside the transaction and reverts after, on a reused pool connection. RS256 JWT verification builds the caller's principal set (user:<sub> + group:<g>); a setup script generates the keypair (private key git-ignored), a mint-token CLI issues demo JWTs, and a seed script creates two tenants and five personas (A admin, A member, restricted insider, restricted outsider, B user). A narrow GET /v1/documents list endpoint proves the chain end-to-end: 401 without a valid token, and with one, returns only documents the caller's principals authorize — RLS is tenant-only, so the endpoint MUST also apply the per-document ACL predicate or members would see restricted titles.

**Blocked by:** 01 — Walking skeleton.

**Status:** ready-for-agent

- [ ] Tenant-setting seam test written first and passing on pooled async connections (applies in-transaction, reverts after)
- [ ] Migrations create the full schema with vector(768), upsert key, hash uniqueness, hardened RLS (missing-ok, FORCE, WITH CHECK, non-owner app role)
- [ ] SQL-seam tests: unset tenant setting returns zero rows (no error); a query omitting the tenant filter returns nothing under the app role; owner bypass impossible for the app role
- [ ] Missing/invalid JWT returns 401; principal set equals user:<sub> plus group:<g> per claim
- [ ] Keypair setup, mint-token CLI, and seed produce working tokens for all five personas across two tenants
- [ ] GET /v1/documents applies tenant scope AND the per-document ACL predicate: outsider never sees restricted titles; tenant B sees nothing of tenant A
- [ ] Coverage gate ratcheted per the plan