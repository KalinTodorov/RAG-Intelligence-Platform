# 06 — Retrieval with ACL in the SQL: authorized set in, ranked candidates out

Spec of record: `specs/rag-dd-platform-v1.md` (FR-3, FR-12 partial, amendments 1/5, AC-2, AC-3).

**What to build:** The retrieval service runs dense (pgvector cosine) and keyword (tsvector/websearch) search, each with the authorized-set predicate INSIDE the SQL WHERE clause: tenant match AND (visibility = 'tenant' OR allowed_principals overlaps the caller's principals). Post-filtering is never the only protection. Results fuse via reciprocal rank fusion (RRF_K=60) from RETRIEVAL_CANDIDATES=40 per leg. HNSW uses hnsw.iterative_scan = strict_order so selective ACL filters do not under-return. An optional document_ids filter may ONLY NARROW the authorized set — it can never widen it (explicit test: requesting a restricted or cross-tenant document id returns nothing from it). Verified at the SQL and API seams: hypothesis property tests (random principals/documents → no unauthorized chunk id ever returned), cross-tenant emptiness, and the RLS backstop (a query omitting the tenant filter returns zero rows under the non-owner app role).

**Blocked by:** 05 — Embed, persist, retry.

**Status:** done (2026-11-26)

- [x] Dense and keyword searches both carry the ACL predicate inside their SQL; restricted chunks are never candidates for unauthorized callers
- [x] RRF fusion (k=60) over 40 candidates per leg produces the ranked candidate set
- [x] hnsw.iterative_scan = strict_order configured; selective-filter under-return covered by a test
- [x] document_ids filter only narrows the authorized set (test with restricted and cross-tenant ids)
- [x] Hypothesis property tests: for random principals and documents, no unauthorized chunk id is ever returned
- [x] Cross-tenant queries return nothing; RLS backstop test passes with the tenant filter omitted
- [x] Coverage gate ratcheted per the plan

Close notes: 197 tests pass, coverage 98.2% (gate 75). Both review axes run; fixes landed for
the missing pure ACL-predicate seam-3 test (compiled-shape unit + hypothesis property, no I/O),
the predicate-only cross-tenant proof (spec seam 4's "also when only the SQL predicate is relied
on": owner role with row_security=off, control asserts both tenants visible, then the WHERE
predicate alone confines results), the duplicated engine fixture (shared app_role_engine in
tests/conftest.py), and the positional-tuple corpus rows (named SeedChunk dataclass).
Deliberate choices: this ticket builds the retrieval SERVICE only (app/retrieval.py) — POST
/v1/query and the API-seam re-verification belong to ticket 07, so tests attach to the pure
RRF/predicate functions and the service's real SQL as the non-owner app role (highest reachable
seam while no endpoint exists, same justification as the worker seam). SET LOCAL
hnsw.iterative_scan='strict_order' is set by retrieve_candidates inside the caller's
tenant_session transaction; a leak test proves it reverts on pooled connections. The
under-return test forces the HNSW path with enable_seqscan/enable_sort=off because at fixture
scale the planner prefers an exact scan (spec accepts that): with the scan off the index's
nearest candidates are all unauthorized and the leg returns ZERO rows; strict_order returns
every authorized row. Retrieval corpora use dedicated tenants so exact-set assertions are not
polluted by other modules' fixtures. Empty/None document_ids means no filter; the dense leg
excludes NULL embeddings; the join to documents supplies only the citation title — the ACL
predicate itself is join-free on copied chunk fields. Keyword leg uses websearch_to_tsquery +
ts_rank with @@ directly (SQLAlchemy's .match() would wrap the tsquery in plainto_tsquery).
Frontier: ticket 07 (grounded answers).