"""Hypothesis property (spec §2.12): for random principals and documents, no
unauthorized chunk id is ever returned by retrieval.

The corpus is randomized once (fixed seed) and seeded as owner; each example
draws a random caller, tenant, query word, and document_ids filter, then runs
the REAL retrieval SQL as the non-owner app role. The oracle is plain Python
set logic over the manifest — independent of the SQL predicate. At fixture
scale (< 40 chunks per tenant) the dense leg must return exactly the
authorized set, so the property asserts equality: no leak AND no under-return.
"""

import asyncio
import random
from collections.abc import Iterator
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.config import Settings
from app.db.models import Chunk, Document, Tenant
from app.db.session import tenant_session
from app.providers import FakeEmbedder
from app.retrieval import dense_search, keyword_search, retrieve_candidates
from app.security import build_principals

PRINCIPAL_POOL = ["user:alice", "user:bob", "group:research", "group:deal", "group:exec"]
WORDS = ["revenue", "ebitda", "guidance", "litigation", "dividend"]
# Dedicated tenants: exact-set assertions must not see other modules' chunks.
TENANTS = [uuid4(), uuid4()]


@dataclass(frozen=True)
class ManifestEntry:
    chunk_id: UUID
    document_id: UUID
    tenant_id: UUID
    visibility: str
    allowed: frozenset[str]
    word: str
    text: str


def _build_corpus() -> list[ManifestEntry]:
    rng = random.Random(606)  # noqa: S311 - randomized fixture, not security
    entries: list[ManifestEntry] = []
    for tenant_index, tenant_id in enumerate(TENANTS):
        for doc_index in range(8):
            document_id = uuid4()
            visibility = "tenant" if rng.random() < 0.35 else "restricted"
            allowed = (
                frozenset(rng.sample(PRINCIPAL_POOL, k=rng.randint(1, 3)))
                if visibility == "restricted"
                else frozenset()
            )
            for chunk_index in range(rng.randint(1, 3)):
                word = rng.choice(WORDS)
                entries.append(
                    ManifestEntry(
                        chunk_id=uuid4(),
                        document_id=document_id,
                        tenant_id=tenant_id,
                        visibility=visibility,
                        allowed=allowed,
                        word=word,
                        text=f"{word} filler {tenant_index} {doc_index} {chunk_index}",
                    )
                )
    return entries


MANIFEST = _build_corpus()
DOCUMENT_IDS = sorted({entry.document_id for entry in MANIFEST})


@pytest.fixture(scope="module")
def seeded_corpus(db_settings: Settings) -> Iterator[None]:
    async def _seed() -> None:
        vectors = dict(
            zip(
                [entry.chunk_id for entry in MANIFEST],
                await FakeEmbedder().embed_documents([entry.text for entry in MANIFEST]),
                strict=True,
            )
        )
        engine = create_async_engine(db_settings.migration_database_url)
        try:
            async with AsyncSession(engine) as session, session.begin():
                session.add_all(
                    [
                        Tenant(id=tenant_id, name=f"Property tenant {i}")
                        for i, tenant_id in enumerate(TENANTS)
                    ]
                )
                await session.flush()
                documents = {
                    entry.document_id: Document(
                        id=entry.document_id,
                        tenant_id=entry.tenant_id,
                        title=f"Property doc {entry.document_id.hex[:8]}",
                        content_hash=uuid4().hex,
                        visibility=entry.visibility,
                        allowed_principals=sorted(entry.allowed),
                        status="ready",
                    )
                    for entry in MANIFEST
                }
                session.add_all(documents.values())
                await session.flush()
                ordinals: dict[UUID, int] = {}
                chunks = []
                for entry in MANIFEST:
                    ordinal = ordinals.get(entry.document_id, 0)
                    ordinals[entry.document_id] = ordinal + 1
                    chunks.append(
                        Chunk(
                            id=entry.chunk_id,
                            document_id=entry.document_id,
                            tenant_id=entry.tenant_id,
                            ordinal=ordinal,
                            text=entry.text,
                            token_count=6,
                            embedding=vectors[entry.chunk_id],
                            visibility=entry.visibility,
                            allowed_principals=sorted(entry.allowed),
                        )
                    )
                session.add_all(chunks)
        finally:
            await engine.dispose()

    asyncio.run(_seed())
    yield


async def _run_retrieval(
    database_url: str,
    tenant_id: UUID,
    principals: frozenset[str],
    word: str,
    document_ids: list[UUID] | None,
) -> tuple[set[UUID], set[UUID], set[UUID]]:
    engine = create_async_engine(database_url)
    try:
        vector = await FakeEmbedder().embed_query(word)
        async with tenant_session(engine, tenant_id) as session:
            dense = await dense_search(session, tenant_id, principals, vector, 40, document_ids)
            keyword = await keyword_search(session, tenant_id, principals, word, 40, document_ids)
            fused = await retrieve_candidates(
                session,
                tenant_id,
                principals,
                vector,
                word,
                candidates=40,
                rrf_k=60,
                document_ids=document_ids,
            )
        return (
            {c.chunk_id for c in dense},
            {c.chunk_id for c in keyword},
            {c.chunk.chunk_id for c in fused},
        )
    finally:
        await engine.dispose()


@given(
    tenant_id=st.sampled_from(TENANTS),
    sub=st.sampled_from(["alice", "bob", "carol"]),
    extra_principals=st.sets(st.sampled_from(PRINCIPAL_POOL), max_size=5),
    word=st.sampled_from(WORDS),
    document_ids=st.one_of(
        st.none(), st.lists(st.sampled_from(DOCUMENT_IDS), max_size=4, unique=True)
    ),
)
@settings(max_examples=40, deadline=None, suppress_health_check=[HealthCheck.too_slow])
def test_no_unauthorized_chunk_id_is_ever_returned(
    db_settings: Settings,
    seeded_corpus: None,
    tenant_id: UUID,
    sub: str,
    extra_principals: set[str],
    word: str,
    document_ids: list[UUID] | None,
) -> None:
    principals = frozenset(build_principals(sub, ())) | extra_principals
    dense_ids, keyword_ids, fused_ids = asyncio.run(
        _run_retrieval(db_settings.database_url, tenant_id, principals, word, document_ids)
    )

    # Oracle: plain set logic over the manifest, no SQL involved.
    authorized = {
        entry.chunk_id
        for entry in MANIFEST
        if entry.tenant_id == tenant_id
        and (entry.visibility == "tenant" or entry.allowed & principals)
        and (not document_ids or entry.document_id in document_ids)
    }
    word_matched = {entry.chunk_id for entry in MANIFEST if entry.word == word}

    assert dense_ids == authorized  # no leak, and no under-return at this scale
    assert keyword_ids == authorized & word_matched
    assert fused_ids == authorized
