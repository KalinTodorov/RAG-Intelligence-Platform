"""hnsw.iterative_scan = strict_order: selective ACL filters must not
under-return.

Geometry: 200 unauthorized chunks cluster around the query vector; the 3
authorized chunks sit on the opposite side. Without iterative scan the HNSW
index offers its ~ef_search nearest candidates (all unauthorized), the ACL
filter drops them all, and the leg returns ZERO rows. strict_order keeps
scanning until the authorized rows are found.

At fixture scale the planner prefers an exact scan (the spec accepts that),
which would never exercise the GUC — so enable_seqscan/enable_sort are turned
off locally to isolate the HNSW path, the plan production uses at corpus
scale. The test then proves the GUC's contract on that path.
"""

import asyncio
import math
import random
from collections.abc import Iterator
from dataclasses import dataclass
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from app.config import Settings
from app.db.models import EMBEDDING_DIM, Chunk, Document, Tenant
from app.db.session import tenant_session
from app.retrieval import dense_search, retrieve_candidates
from app.security import build_principals

NEAR_COUNT = 200
FAR_COUNT = 3
# Dedicated tenant: exact-set assertions must not see other modules' chunks.
TENANT = uuid4()
INSIDER = frozenset(build_principals("insider", ("research", "deal-confidential")))


@dataclass(frozen=True)
class SelectiveCorpus:
    near: list[UUID]
    far: list[UUID]
    base: list[float]


def _unit_noise(rng: random.Random, scale: float) -> list[float]:
    values = [rng.gauss(0.0, scale) for _ in range(EMBEDDING_DIM)]
    norm = math.sqrt(sum(value * value for value in values))
    return [value / norm for value in values]


@pytest.fixture(scope="module")
def selective_corpus(db_settings: Settings) -> Iterator[SelectiveCorpus]:
    rng = random.Random(20261126)  # noqa: S311 - deterministic test geometry, not security
    base = _unit_noise(rng, 1.0)
    near_doc, far_doc = uuid4(), uuid4()
    near_ids = [uuid4() for _ in range(NEAR_COUNT)]
    far_ids = [uuid4() for _ in range(FAR_COUNT)]

    async def _seed() -> None:
        engine = create_async_engine(db_settings.migration_database_url)
        try:
            async with AsyncSession(engine) as session, session.begin():
                session.add(Tenant(id=TENANT, name="HNSW scan tenant"))
                await session.flush()
                session.add_all(
                    [
                        Document(
                            id=near_doc,
                            tenant_id=TENANT,
                            title="Other team's restricted filing",
                            content_hash=uuid4().hex,
                            visibility="restricted",
                            allowed_principals=["group:other-team"],
                            status="ready",
                        ),
                        Document(
                            id=far_doc,
                            tenant_id=TENANT,
                            title="Deal-confidential target memo",
                            content_hash=uuid4().hex,
                            visibility="restricted",
                            allowed_principals=["group:deal-confidential"],
                            status="ready",
                        ),
                    ]
                )
                await session.flush()
                chunks = []
                for ordinal, chunk_id in enumerate(near_ids):
                    vector = [b + n for b, n in zip(base, _unit_noise(rng, 0.01), strict=True)]
                    chunks.append(
                        Chunk(
                            id=chunk_id,
                            document_id=near_doc,
                            tenant_id=TENANT,
                            ordinal=ordinal,
                            text=f"Filler document chunk number {ordinal}.",
                            token_count=6,
                            embedding=vector,
                            visibility="restricted",
                            allowed_principals=["group:other-team"],
                        )
                    )
                for ordinal, chunk_id in enumerate(far_ids):
                    vector = [-b + n for b, n in zip(base, _unit_noise(rng, 0.01), strict=True)]
                    chunks.append(
                        Chunk(
                            id=chunk_id,
                            document_id=far_doc,
                            tenant_id=TENANT,
                            ordinal=ordinal,
                            text=f"Confidential target chunk {ordinal}.",
                            token_count=5,
                            embedding=vector,
                            visibility="restricted",
                            allowed_principals=["group:deal-confidential"],
                        )
                    )
                session.add_all(chunks)
        finally:
            await engine.dispose()

    asyncio.run(_seed())
    return SelectiveCorpus(near=near_ids, far=far_ids, base=base)


async def test_selective_filter_under_returns_without_iterative_scan(
    app_role_engine: AsyncEngine, selective_corpus: SelectiveCorpus
) -> None:
    """Control: with the scan off, the index's nearest candidates are all
    unauthorized, so the ACL filter empties the result — the under-return
    strict_order exists to prevent."""
    async with tenant_session(app_role_engine, TENANT) as session:
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        await session.execute(text("SET LOCAL enable_sort = off"))
        await session.execute(text("SET LOCAL hnsw.iterative_scan = 'off'"))
        rows = await dense_search(session, TENANT, INSIDER, selective_corpus.base, 40)
    assert rows == []


async def test_strict_order_returns_every_authorized_chunk(
    app_role_engine: AsyncEngine, selective_corpus: SelectiveCorpus
) -> None:
    async with tenant_session(app_role_engine, TENANT) as session:
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        await session.execute(text("SET LOCAL enable_sort = off"))
        fused = await retrieve_candidates(
            session,
            TENANT,
            INSIDER,
            selective_corpus.base,
            "confidential target",
            candidates=40,
            rrf_k=60,
        )
        scan_mode = (await session.execute(text("SHOW hnsw.iterative_scan"))).scalar_one()
    assert scan_mode == "strict_order"
    assert {c.chunk.chunk_id for c in fused} == set(selective_corpus.far)
    assert all(c.chunk.title == "Deal-confidential target memo" for c in fused)


async def test_strict_order_setting_is_transaction_local(
    app_role_engine: AsyncEngine, selective_corpus: SelectiveCorpus
) -> None:
    """The GUC must not leak past the retrieval transaction onto pooled
    connections — the same hazard as the tenant setting."""
    async with tenant_session(app_role_engine, TENANT) as session:
        await retrieve_candidates(
            session,
            TENANT,
            INSIDER,
            selective_corpus.base,
            "confidential target",
            candidates=40,
            rrf_k=60,
        )
    async with app_role_engine.connect() as conn:
        scan_mode = (await conn.execute(text("SHOW hnsw.iterative_scan"))).scalar_one()
    assert scan_mode == "off"
