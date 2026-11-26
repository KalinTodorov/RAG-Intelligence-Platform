# 08 — Live ACL grant/revoke: admin PATCH changes the next answer

Spec of record: `specs/rag-dd-platform-v1.md` (FR-5, AC-4).

**What to build:** A firm admin changes a document's visibility and allowed_principals via PATCH /v1/documents/{id}/acl; the document and ALL its chunks update in one transaction, and the change applies to the very next query with no re-ingestion. Members receive 403. This is the headline demo: the restricted-file outsider asks the ACL-negative question and abstains → the admin grants the outsider's principal → the same outsider asks again and now receives the cited answer → the admin revokes → abstention returns. The whole sequence is provable through the API seam with the seeded personas.

**Blocked by:** 07 — Grounded answers.

**Status:** ready-for-agent

- [ ] PATCH requires role admin; member attempts return 403
- [ ] Document and all chunks update atomically in one transaction (no stale-permission window)
- [ ] Grant takes effect on the next query without re-ingestion (API-seam test: abstain → grant → cited answer)
- [ ] Revoke takes effect on the next query (answer → revoke → abstain)
- [ ] Validation mirrors upload rules: restricted requires allowed_principals
- [ ] Coverage gate ratcheted per the plan