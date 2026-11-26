"""Retrieval ACL at the SQL seam: real Postgres, the non-owner app role.

Ticket 06's retrieval service is not yet reachable through the API (POST
/v1/query lands in ticket 07, which re-verifies these properties end-to-end),
so the highest reachable seam is the service's own SQL against the real
database — the same justification as the worker seam. Reads run under
tenant_session as rag_app so RLS is active — except the predicate-only proof
at the bottom, which deliberately bypasses RLS to isolate the WHERE clause.

The corpus lives under DEDICATED tenants (not the shared persona tenants) so
exact-set assertions are not polluted by other modules' fixtures.
"""

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from app.config import Settings
from app.db.models import Chunk, Document, Tenant
from app.db.session import tenant_session
from app.providers import FakeEmbedder
from app.retrieval import dense_search, keyword_search, retrieve_candidates

QUERY_TEXT = "revenue"
TENANT_A = uuid4()
TENANT_B = uuid4()

# Principal sets mirror the demo personas' shape (user + groups); the admin
# is principal-scoped like everyone else.
CALLERS: dict[str, tuple[UUID, frozenset[str]]] = {
    "outsider": (TENANT_A, frozenset({"user:outsider", "group:research"})),
    "admin-a": (TENANT_A, frozenset({"user:admin-a", "group:deal-team"})),
    "insider": (
        TENANT_A,
        frozenset({"user:insider", "group:research", "group:deal-confidential"}),
    ),
    "member-a": (TENANT_A, frozenset({"user:member-a", "group:research"})),
    "user-b": (TENANT_B, frozenset({"user:user-b", "group:research"})),
}


@dataclass(frozen=True)
class Corpus:
    chunks: dict[str, UUID]
    documents: dict[str, UUID]


@dataclass(frozen=True)
class SeedChunk:
    name: str
    doc: str
    tenant: UUID
    visibility: str
    allowed: list[str]
    page_start: int
    page_end: int
    section: str | None


@pytest.fixture(scope="module")
def corpus(db_settings: Settings) -> Iterator[Corpus]:
    """Two tenants, tenant-wide and restricted documents, embedded chunks.

    The revenue keyword appears in public AND restricted chunks, so only the
    in-SQL ACL predicate — not the query text — can keep them apart.
    """
    ids = {
        name: uuid4()
        for name in (
            "pub_revenue",
            "pub_risk",
            "res_revenue",
            "res_notes",
            "usr_revenue",
            "b_revenue",
            "noemb",
            "pub_doc",
            "res_doc",
            "usr_doc",
            "b_doc",
        )
    }
    texts = {
        "pub_revenue": "Revenue grew to twelve billion dollars in fiscal 2024.",
        "pub_risk": "Risk factors include supply chain concentration.",
        "res_revenue": "Revenue guidance for the merger target is nine billion.",
        "res_notes": "Confidential valuation notes for the deal team.",
        "usr_revenue": "Revenue restatement details reserved for member-a.",
        "b_revenue": "Revenue of beta partners is five billion.",
        "noemb": "Placeholder awaiting embedding.",
    }

    async def _seed() -> None:
        vectors = dict(
            zip(
                texts.keys(),
                await FakeEmbedder().embed_documents(list(texts.values())),
                strict=True,
            )
        )
        engine = create_async_engine(db_settings.migration_database_url)
        try:
            async with AsyncSession(engine) as session, session.begin():
                session.add_all(
                    [
                        Tenant(id=TENANT_A, name="Retrieval tenant A"),
                        Tenant(id=TENANT_B, name="Retrieval tenant B"),
                    ]
                )
                await session.flush()
                session.add_all(
                    [
                        Document(
                            id=ids["pub_doc"],
                            tenant_id=TENANT_A,
                            title="Retrieval public filing",
                            content_hash=uuid4().hex,
                            visibility="tenant",
                            status="ready",
                        ),
                        Document(
                            id=ids["res_doc"],
                            tenant_id=TENANT_A,
                            title="Retrieval confidential memo",
                            content_hash=uuid4().hex,
                            visibility="restricted",
                            allowed_principals=["group:deal-confidential"],
                            status="ready",
                        ),
                        Document(
                            id=ids["usr_doc"],
                            tenant_id=TENANT_A,
                            title="Retrieval member-only note",
                            content_hash=uuid4().hex,
                            visibility="restricted",
                            allowed_principals=["user:member-a"],
                            status="ready",
                        ),
                        Document(
                            id=ids["b_doc"],
                            tenant_id=TENANT_B,
                            title="Retrieval beta filing",
                            content_hash=uuid4().hex,
                            visibility="tenant",
                            status="ready",
                        ),
                    ]
                )
                await session.flush()
                rows = [
                    SeedChunk("pub_revenue", "pub_doc", TENANT_A, "tenant", [], 1, 2, "Item 7"),
                    SeedChunk("pub_risk", "pub_doc", TENANT_A, "tenant", [], 3, 3, "Item 1A"),
                    SeedChunk(
                        "res_revenue",
                        "res_doc",
                        TENANT_A,
                        "restricted",
                        ["group:deal-confidential"],
                        1,
                        1,
                        None,
                    ),
                    SeedChunk(
                        "res_notes",
                        "res_doc",
                        TENANT_A,
                        "restricted",
                        ["group:deal-confidential"],
                        2,
                        2,
                        None,
                    ),
                    SeedChunk(
                        "usr_revenue",
                        "usr_doc",
                        TENANT_A,
                        "restricted",
                        ["user:member-a"],
                        1,
                        1,
                        None,
                    ),
                    SeedChunk("b_revenue", "b_doc", TENANT_B, "tenant", [], 1, 1, None),
                    SeedChunk("noemb", "pub_doc", TENANT_A, "tenant", [], 9, 9, None),
                ]
                session.add_all(
                    [
                        Chunk(
                            id=ids[row.name],
                            document_id=ids[row.doc],
                            tenant_id=row.tenant,
                            ordinal=ordinal,
                            text=texts[row.name],
                            section=row.section,
                            page_start=row.page_start,
                            page_end=row.page_end,
                            token_count=10,
                            embedding=None if row.name == "noemb" else vectors[row.name],
                            visibility=row.visibility,
                            allowed_principals=row.allowed,
                        )
                        for ordinal, row in enumerate(rows)
                    ]
                )
        finally:
            await engine.dispose()

    asyncio.run(_seed())
    return Corpus(
        chunks={name: ids[name] for name in texts},
        documents={name: ids[name] for name in ("pub_doc", "res_doc", "usr_doc", "b_doc")},
    )


async def query_vector() -> list[float]:
    return await FakeEmbedder().embed_query(QUERY_TEXT)


# Dense returns every authorized embedded chunk (corpus < 40 per tenant);
# keyword returns the authorized subset matching the query text.
EXPECTED: dict[str, tuple[set[str], set[str]]] = {
    "outsider": ({"pub_revenue", "pub_risk"}, {"pub_revenue"}),
    "admin-a": ({"pub_revenue", "pub_risk"}, {"pub_revenue"}),
    "insider": (
        {"pub_revenue", "pub_risk", "res_revenue", "res_notes"},
        {"pub_revenue", "res_revenue"},
    ),
    "member-a": ({"pub_revenue", "pub_risk", "usr_revenue"}, {"pub_revenue", "usr_revenue"}),
    "user-b": ({"b_revenue"}, {"b_revenue"}),
}


@pytest.mark.parametrize("persona", list(EXPECTED))
async def test_both_legs_return_only_authorized_chunks(
    app_role_engine: AsyncEngine, corpus: Corpus, persona: str
) -> None:
    expected_dense, expected_keyword = EXPECTED[persona]
    tenant_id, principals = CALLERS[persona]
    async with tenant_session(app_role_engine, tenant_id) as session:
        dense = await dense_search(session, tenant_id, principals, await query_vector(), 40)
        keyword = await keyword_search(session, tenant_id, principals, QUERY_TEXT, 40)
    assert {c.chunk_id for c in dense} == {corpus.chunks[name] for name in expected_dense}
    assert {c.chunk_id for c in keyword} == {corpus.chunks[name] for name in expected_keyword}


async def test_answer_only_in_restricted_file_is_invisible_to_outsider(
    app_role_engine: AsyncEngine, corpus: Corpus
) -> None:
    """The merger-target answer exists only in the restricted memo: the
    insider's keyword leg finds it, the outsider's and tenant B's find nothing."""
    text = "merger target"
    async with tenant_session(app_role_engine, TENANT_A) as session:
        insider = await keyword_search(session, TENANT_A, CALLERS["insider"][1], text, 40)
        outsider = await keyword_search(session, TENANT_A, CALLERS["outsider"][1], text, 40)
    assert {c.chunk_id for c in insider} == {corpus.chunks["res_revenue"]}
    assert outsider == []
    async with tenant_session(app_role_engine, TENANT_B) as session:
        cross_tenant = await keyword_search(session, TENANT_B, CALLERS["user-b"][1], text, 40)
    assert cross_tenant == []


NARROWING_CASES = [
    ("insider", ["pub_doc"], {"pub_revenue", "pub_risk"}),
    ("outsider", ["res_doc"], set()),  # restricted id contributes nothing
    ("outsider", ["pub_doc", "res_doc"], {"pub_revenue", "pub_risk"}),
    ("user-b", ["pub_doc"], set()),  # cross-tenant id contributes nothing
    ("insider", ["b_doc"], set()),  # cross-tenant id contributes nothing
    ("insider", [], {"pub_revenue", "pub_risk", "res_revenue", "res_notes"}),
]


@pytest.mark.parametrize(
    ("persona", "doc_names", "expected"),
    NARROWING_CASES,
    ids=[f"{p}-{'+'.join(d) or 'empty'}" for p, d, _ in NARROWING_CASES],
)
async def test_document_ids_only_narrows_the_authorized_set(
    app_role_engine: AsyncEngine,
    corpus: Corpus,
    persona: str,
    doc_names: list[str],
    expected: set[str],
) -> None:
    tenant_id, principals = CALLERS[persona]
    document_ids = [corpus.documents[name] for name in doc_names]
    expected_ids = {corpus.chunks[name] for name in expected}
    expected_keyword = expected_ids & {
        corpus.chunks[name] for name in ("pub_revenue", "res_revenue", "usr_revenue", "b_revenue")
    }
    async with tenant_session(app_role_engine, tenant_id) as session:
        dense = await dense_search(
            session, tenant_id, principals, await query_vector(), 40, document_ids
        )
        keyword = await keyword_search(session, tenant_id, principals, QUERY_TEXT, 40, document_ids)
    assert {c.chunk_id for c in dense} == expected_ids
    assert {c.chunk_id for c in keyword} == expected_keyword


async def test_unknown_document_id_returns_nothing(
    app_role_engine: AsyncEngine, corpus: Corpus
) -> None:
    principals = CALLERS["insider"][1]
    async with tenant_session(app_role_engine, TENANT_A) as session:
        dense = await dense_search(
            session, TENANT_A, principals, await query_vector(), 40, [uuid4()]
        )
        keyword = await keyword_search(session, TENANT_A, principals, QUERY_TEXT, 40, [uuid4()])
    assert dense == []
    assert keyword == []


async def test_dense_leg_skips_chunks_without_embeddings(
    app_role_engine: AsyncEngine, corpus: Corpus
) -> None:
    principals = CALLERS["outsider"][1]
    async with tenant_session(app_role_engine, TENANT_A) as session:
        dense = await dense_search(session, TENANT_A, principals, await query_vector(), 40)
        keyword = await keyword_search(session, TENANT_A, principals, "placeholder", 40)
    assert corpus.chunks["noemb"] not in {c.chunk_id for c in dense}
    assert {c.chunk_id for c in keyword} == {corpus.chunks["noemb"]}


async def test_retrieve_candidates_fuses_legs_with_rrf_and_metadata(
    app_role_engine: AsyncEngine, corpus: Corpus
) -> None:
    settings = Settings()
    assert (settings.retrieval_candidates, settings.rrf_k) == (40, 60)
    principals = CALLERS["insider"][1]
    async with tenant_session(app_role_engine, TENANT_A) as session:
        dense = await dense_search(
            session, TENANT_A, principals, await query_vector(), settings.retrieval_candidates
        )
        keyword = await keyword_search(
            session, TENANT_A, principals, QUERY_TEXT, settings.retrieval_candidates
        )
        fused = await retrieve_candidates(
            session,
            TENANT_A,
            principals,
            await query_vector(),
            QUERY_TEXT,
            candidates=settings.retrieval_candidates,
            rrf_k=settings.rrf_k,
        )

    # Independent RRF oracle over the two legs' actual ranks.
    oracle: dict[UUID, float] = {}
    for leg in (dense, keyword):
        for rank, chunk in enumerate(leg, start=1):
            oracle[chunk.chunk_id] = oracle.get(chunk.chunk_id, 0.0) + 1 / (60 + rank)
    assert {c.chunk.chunk_id for c in fused} == set(oracle)
    scores = [c.score for c in fused]
    assert scores == sorted(scores, reverse=True)
    for candidate in fused:
        assert candidate.score == oracle[candidate.chunk.chunk_id]

    by_id = {c.chunk.chunk_id: c.chunk for c in fused}
    public = by_id[corpus.chunks["pub_revenue"]]
    assert public.title == "Retrieval public filing"
    assert public.text == "Revenue grew to twelve billion dollars in fiscal 2024."
    assert (public.page_start, public.page_end, public.section) == (1, 2, "Item 7")
    assert by_id[corpus.chunks["res_revenue"]].title == "Retrieval confidential memo"


async def test_candidate_limit_truncates_each_leg(
    app_role_engine: AsyncEngine, corpus: Corpus
) -> None:
    principals = CALLERS["insider"][1]
    async with tenant_session(app_role_engine, TENANT_A) as session:
        fused = await retrieve_candidates(
            session,
            TENANT_A,
            principals,
            await query_vector(),
            QUERY_TEXT,
            candidates=1,
            rrf_k=60,
        )
    assert 1 <= len(fused) <= 2  # at most one candidate per leg


async def test_retrieval_shaped_query_without_tenant_filter_is_backstopped_by_rls(
    app_role_engine: AsyncEngine, corpus: Corpus
) -> None:
    """Deliberately omit the ACL/tenant predicate from retrieval-shaped SQL:
    RLS alone must still confine rows to the session's tenant, and an unset
    setting must fail closed to zero rows."""
    vector = await query_vector()
    ts_query = func.websearch_to_tsquery("english", QUERY_TEXT)
    dense_stmt = select(Chunk.id).order_by(Chunk.embedding.cosine_distance(vector)).limit(40)
    keyword_stmt = select(Chunk.id).where(Chunk.content_tsv.op("@@")(ts_query)).limit(40)
    tenant_a_chunks = {
        corpus.chunks[name]
        for name in ("pub_revenue", "pub_risk", "res_revenue", "res_notes", "usr_revenue", "noemb")
    }

    async with tenant_session(app_role_engine, TENANT_A) as session:
        dense_ids = set((await session.execute(dense_stmt)).scalars().all())
        keyword_ids = set((await session.execute(keyword_stmt)).scalars().all())
    assert dense_ids <= tenant_a_chunks
    assert corpus.chunks["b_revenue"] not in dense_ids | keyword_ids
    assert keyword_ids == {
        corpus.chunks[name] for name in ("pub_revenue", "res_revenue", "usr_revenue")
    }

    async with tenant_session(app_role_engine, TENANT_B) as session:
        dense_ids = set((await session.execute(dense_stmt)).scalars().all())
        keyword_ids = set((await session.execute(keyword_stmt)).scalars().all())
    assert dense_ids == {corpus.chunks["b_revenue"]}
    assert keyword_ids == {corpus.chunks["b_revenue"]}

    async with app_role_engine.connect() as conn:
        assert (await conn.execute(dense_stmt)).scalars().all() == []
        assert (await conn.execute(keyword_stmt)).scalars().all() == []


async def test_cross_tenant_predicate_alone_holds_without_rls(
    db_settings: Settings, corpus: Corpus
) -> None:
    """Spec seam 4: cross-tenant emptiness must hold 'also when only the SQL
    predicate is relied on'. The migration role is a superuser, so RLS is out
    of the picture for it (the control proves both tenants are visible);
    only the WHERE predicate can enforce isolation here."""
    engine = create_async_engine(db_settings.migration_database_url)
    try:
        async with AsyncSession(engine) as session:
            await session.execute(text("SET row_security = off"))
            visible = set((await session.execute(select(Chunk.id))).scalars().all())
            assert corpus.chunks["pub_revenue"] in visible
            assert corpus.chunks["b_revenue"] in visible  # RLS really is bypassed

            dense = await dense_search(
                session, TENANT_B, CALLERS["user-b"][1], await query_vector(), 40
            )
            keyword = await keyword_search(session, TENANT_B, CALLERS["user-b"][1], QUERY_TEXT, 40)
            assert {c.chunk_id for c in dense} == {corpus.chunks["b_revenue"]}
            assert {c.chunk_id for c in keyword} == {corpus.chunks["b_revenue"]}

            # The per-document ACL also stands on the predicate alone.
            outsider = await dense_search(
                session, TENANT_A, CALLERS["outsider"][1], await query_vector(), 40
            )
            assert {c.chunk_id for c in outsider} == {
                corpus.chunks["pub_revenue"],
                corpus.chunks["pub_risk"],
            }
    finally:
        await engine.dispose()
