"""Seam 4: direct SQL against real Postgres — the RLS backstop only.

Deliberately below the API because the API always sets the tenant filter.
These tests prove the database-enforced backstop: a query that forgets its
filter still cannot cross tenants, an unset setting fails closed with zero
rows (never an error), and the non-owner app role cannot bypass any of it.
"""

import asyncio
from collections.abc import Iterator
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from app.config import Settings
from app.db.models import Chunk, Document, Tenant
from app.db.session import tenant_session

TENANT_A = uuid4()
TENANT_B = uuid4()
DOC_A_PUBLIC = uuid4()
DOC_A_RESTRICTED = uuid4()
DOC_B_PUBLIC = uuid4()


@pytest.fixture(scope="module")
def seeded(db_settings: Settings) -> Iterator[None]:
    """Seed two tenants, three documents, and chunks as the OWNER role."""

    async def _seed() -> None:
        engine = create_async_engine(db_settings.migration_database_url)
        try:
            async with AsyncSession(engine) as session, session.begin():
                # No ORM relationships: flush each FK level explicitly.
                session.add_all(
                    [Tenant(id=TENANT_A, name="Tenant A"), Tenant(id=TENANT_B, name="Tenant B")]
                )
                await session.flush()
                session.add_all(
                    [
                        Document(
                            id=DOC_A_PUBLIC,
                            tenant_id=TENANT_A,
                            title="A public filing",
                            content_hash="a" * 64,
                            visibility="tenant",
                        ),
                        Document(
                            id=DOC_A_RESTRICTED,
                            tenant_id=TENANT_A,
                            title="A restricted memo",
                            content_hash="b" * 64,
                            visibility="restricted",
                            allowed_principals=["group:deal-confidential"],
                        ),
                        Document(
                            id=DOC_B_PUBLIC,
                            tenant_id=TENANT_B,
                            title="B public filing",
                            content_hash="c" * 64,
                            visibility="tenant",
                        ),
                    ]
                )
                await session.flush()
                session.add_all(
                    [
                        Chunk(
                            document_id=DOC_A_PUBLIC,
                            tenant_id=TENANT_A,
                            ordinal=0,
                            text="A public chunk",
                            visibility="tenant",
                        ),
                        Chunk(
                            document_id=DOC_A_RESTRICTED,
                            tenant_id=TENANT_A,
                            ordinal=0,
                            text="A restricted chunk",
                            visibility="restricted",
                            allowed_principals=["group:deal-confidential"],
                        ),
                        Chunk(
                            document_id=DOC_B_PUBLIC,
                            tenant_id=TENANT_B,
                            ordinal=0,
                            text="B public chunk",
                            visibility="tenant",
                        ),
                    ]
                )
        finally:
            await engine.dispose()

    asyncio.run(_seed())
    yield


def app_engine(settings: Settings) -> AsyncEngine:
    # pool_size=1 forces physical-connection reuse, the pooled-connection hazard.
    return create_async_engine(settings.database_url, pool_size=1, max_overflow=0)


async def test_unset_tenant_setting_returns_zero_rows_without_error(
    db_settings: Settings, seeded: None
) -> None:
    engine = app_engine(db_settings)
    try:
        async with engine.connect() as conn:
            doc_count = (await conn.execute(text("SELECT count(*) FROM documents"))).scalar_one()
            chunk_count = (await conn.execute(text("SELECT count(*) FROM chunks"))).scalar_one()
            assert doc_count == 0
            assert chunk_count == 0
    finally:
        await engine.dispose()


async def test_query_omitting_tenant_filter_returns_only_setting_tenant(
    db_settings: Settings, seeded: None
) -> None:
    engine = app_engine(db_settings)
    try:
        async with tenant_session(engine, TENANT_A) as session:
            doc_ids = set((await session.execute(select(Document.id))).scalars().all())
            chunk_texts = set((await session.execute(select(Chunk.text))).scalars().all())
            assert doc_ids == {DOC_A_PUBLIC, DOC_A_RESTRICTED}
            assert chunk_texts == {"A public chunk", "A restricted chunk"}
        async with tenant_session(engine, TENANT_B) as session:
            doc_ids = set((await session.execute(select(Document.id))).scalars().all())
            assert doc_ids == {DOC_B_PUBLIC}
    finally:
        await engine.dispose()


async def test_reused_pool_connection_after_tenant_transaction_fails_closed(
    db_settings: Settings, seeded: None
) -> None:
    """Regression: after a local set_config reverts, the custom GUC reads as ''
    (not NULL) on the reused connection — the policy must still yield zero rows,
    not a uuid-cast error."""
    engine = app_engine(db_settings)
    try:
        async with tenant_session(engine, TENANT_A) as session:
            assert (await session.execute(select(Document.id))).scalars().all()
        async with engine.connect() as conn:
            count = (await conn.execute(text("SELECT count(*) FROM documents"))).scalar_one()
            assert count == 0
    finally:
        await engine.dispose()


async def test_explicit_cross_tenant_filter_still_returns_nothing(
    db_settings: Settings, seeded: None
) -> None:
    engine = app_engine(db_settings)
    try:
        async with tenant_session(engine, TENANT_B) as session:
            rows = (
                (await session.execute(select(Document).where(Document.tenant_id == TENANT_A)))
                .scalars()
                .all()
            )
            assert rows == []
    finally:
        await engine.dispose()


async def test_app_role_cannot_bypass_rls(db_settings: Settings, seeded: None) -> None:
    engine = app_engine(db_settings)
    try:
        async with engine.connect() as conn:
            role_flags = (
                await conn.execute(
                    text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
                )
            ).one()
            assert tuple(role_flags) == (False, False)
            owner = (
                await conn.execute(
                    text("SELECT tableowner FROM pg_tables WHERE tablename = 'documents'")
                )
            ).scalar_one()
            assert owner != "rag_app"
            with pytest.raises(ProgrammingError):
                await conn.execute(text("ALTER TABLE documents DISABLE ROW LEVEL SECURITY"))
            await conn.rollback()
            with pytest.raises(ProgrammingError):
                await conn.execute(text(f"SET ROLE {owner}"))
            await conn.rollback()
    finally:
        await engine.dispose()


async def test_with_check_rejects_cross_tenant_insert(db_settings: Settings, seeded: None) -> None:
    engine = app_engine(db_settings)
    try:
        with pytest.raises(ProgrammingError, match="row-level security"):
            async with tenant_session(engine, TENANT_A) as session:
                session.add(
                    Document(
                        id=uuid4(),
                        tenant_id=TENANT_B,
                        title="smuggled",
                        content_hash="d" * 64,
                        visibility="tenant",
                    )
                )
                await session.flush()
    finally:
        await engine.dispose()


async def test_chunks_carry_the_same_backstop(db_settings: Settings, seeded: None) -> None:
    engine = app_engine(db_settings)
    try:
        with pytest.raises(ProgrammingError, match="row-level security"):
            async with tenant_session(engine, TENANT_A) as session:
                session.add(
                    Chunk(
                        id=uuid4(),
                        document_id=DOC_B_PUBLIC,
                        tenant_id=TENANT_B,
                        ordinal=99,
                        text="smuggled chunk",
                        visibility="tenant",
                    )
                )
                await session.flush()
        async with engine.connect() as conn:
            count = (await conn.execute(text("SELECT count(*) FROM chunks"))).scalar_one()
            assert count == 0
    finally:
        await engine.dispose()


async def test_upsert_key_and_hash_uniqueness_exist(db_settings: Settings, seeded: None) -> None:
    """Schema acceptance (ticket 02 checklist), not RLS behavior: unique
    (document_id, ordinal) and per-tenant (tenant_id, content_hash), proven by
    the database rejecting duplicates. Direct SQL because constraints are
    unreachable through the narrow listing endpoint."""
    engine = create_async_engine(db_settings.migration_database_url)
    try:
        async with engine.connect() as conn:
            with pytest.raises(IntegrityError, match="uq_chunks_document_ordinal"):
                async with conn.begin_nested():
                    await conn.execute(
                        Chunk.__table__.insert().values(
                            id=uuid4(),
                            document_id=DOC_A_PUBLIC,
                            tenant_id=TENANT_A,
                            ordinal=0,
                            text="duplicate ordinal",
                            visibility="tenant",
                        )
                    )
            with pytest.raises(IntegrityError, match="uq_documents_tenant_content_hash"):
                async with conn.begin_nested():
                    await conn.execute(
                        Document.__table__.insert().values(
                            id=uuid4(),
                            tenant_id=TENANT_A,
                            title="duplicate hash",
                            content_hash="a" * 64,
                            visibility="tenant",
                        )
                    )
            # Same hash in another tenant is allowed (per-tenant dedup);
            # the savepoint rolls back so module seed data stays pristine.
            async with conn.begin_nested() as savepoint:
                await conn.execute(
                    Document.__table__.insert().values(
                        id=uuid4(),
                        tenant_id=TENANT_B,
                        title="same hash other tenant",
                        content_hash="a" * 64,
                        visibility="tenant",
                    )
                )
                await savepoint.rollback()
    finally:
        await engine.dispose()


async def test_embedding_column_is_vector_768(db_settings: Settings, seeded: None) -> None:
    """Schema acceptance (ticket 02 checklist): vector(768), enforced by the
    database. Direct SQL because no API surface writes embeddings yet."""
    engine = app_engine(db_settings)
    try:
        async with tenant_session(engine, TENANT_A) as session:
            atttypmod = (
                await session.execute(
                    text(
                        "SELECT atttypmod FROM pg_attribute "
                        "WHERE attrelid = 'chunks'::regclass AND attname = 'embedding'"
                    )
                )
            ).scalar_one()
            # pgvector stores the dimension in atttypmod.
            assert atttypmod == 768
            await session.execute(
                Chunk.__table__.update()
                .where(Chunk.document_id == DOC_A_PUBLIC)
                .values(embedding=[0.1] * 768)
            )
        with pytest.raises(DBAPIError, match="expected 768 dimensions"):
            async with tenant_session(engine, TENANT_A) as session:
                await session.execute(
                    Chunk.__table__.update()
                    .where(Chunk.document_id == DOC_A_PUBLIC)
                    .values(embedding=[0.1] * 1536)
                )
    finally:
        await engine.dispose()
