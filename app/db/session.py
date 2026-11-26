from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

TENANT_SETTING = "app.tenant_id"


@asynccontextmanager
async def tenant_session(engine: AsyncEngine, tenant_id: UUID) -> AsyncIterator[AsyncSession]:
    """One transaction with the RLS tenant setting scoped to it.

    set_config(..., true) is transaction-local: it is a no-op outside a
    transaction and reverts on commit/rollback, so a pooled connection never
    carries one request's tenant into the next.
    """
    async with AsyncSession(engine, expire_on_commit=False) as session, session.begin():
        await session.execute(
            text("SELECT set_config(:name, :tenant_id, true)"),
            {"name": TENANT_SETTING, "tenant_id": str(tenant_id)},
        )
        yield session
