# 06 — Retrieval with ACL in the SQL: authorized set in, ranked candidates out

Spec of record: `specs/rag-dd-platform-v1.md` (FR-3, FR-12 partial, amendments 1/5, AC-2, AC-3).

**What to build:** The retrieval service runs dense (pgvector cosine) and keyword (tsvector/websearch) search, each with the authorized-set predicate INSIDE the SQL WHERE clause: tenant match AND (visibility = 'tenant' OR allowed_principals overlaps the caller's principals). Post-filtering is never the only protection. Results fuse via reciprocal rank fusion (RRF_K=60) from RETRIEVAL_CANDIDATES=40 per leg. HNSW uses hnsw.iterative_scan = strict_order so selective ACL filters do not under-return. An optional document_ids filter may ONLY NARROW the authorized set — it can never widen it (explicit test: requesting a restricted or cross-tenant document id returns nothing from it). Verified at the SQL and API seams: hypothesis property tests (random principals/documents → no unauthorized chunk id ever returned), cross-tenant emptiness, and the RLS backstop (a query omitting the tenant filter returns zero rows under the non-owner app role).

**Blocked by:** 05 — Embed, persist, retry.

**Status:** ready-for-agent

- [ ] Dense and keyword searches both carry the ACL predicate inside their SQL; restricted chunks are never candidates for unauthorized callers
- [ ] RRF fusion (k=60) over 40 candidates per leg produces the ranked candidate set
- [ ] hnsw.iterative_scan = strict_order configured; selective-filter under-return covered by a test
- [ ] document_ids filter only narrows the authorized set (test with restricted and cross-tenant ids)
- [ ] Hypothesis property tests: for random principals and documents, no unauthorized chunk id is ever returned
- [ ] Cross-tenant queries return nothing; RLS backstop test passes with the tenant filter omitted
- [ ] Coverage gate ratcheted per the plan