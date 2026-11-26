"""Seam 4: the per-transaction tenant-setting seam on pooled async connections.

set_config(..., true) is a no-op outside a transaction. These tests prove the
setting applies inside the transaction and reverts after, on a REUSED pool
connection (pool_size=1 forces the same physical connection to be handed out).

Direct SQL is justified here (ticket 02 mandates this as the FIRST test): GUC
transaction semantics are database behavior unreachable through the API, which
always sets the setting correctly. The owner role is used because GUC semantics
are role-independent; the RLS consequences are tested under the app role in
test_rls_backstop.py.
"""

from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.db.session import tenant_session


async def test_tenant_setting_applies_in_transaction_and_reverts_after(pg_owner_url: str) -> None:
    engine = create_async_engine(pg_owner_url, pool_size=1, max_overflow=0)
    tenant_id = uuid4()
    try:
        async with tenant_session(engine, tenant_id) as session:
            inside = (
                await session.execute(text("SELECT current_setting('app.tenant_id', true)"))
            ).scalar_one()
            assert inside == str(tenant_id)
        # Same pooled connection, outside the transaction: the setting must be gone.
        # Postgres keeps a defined placeholder for custom GUCs after a local set
        # reverts, so "unset" reads as NULL or '' — both must fail closed in RLS.
        async with engine.connect() as conn:
            after = (
                await conn.execute(text("SELECT current_setting('app.tenant_id', true)"))
            ).scalar_one()
            assert after in (None, "")
    finally:
        await engine.dispose()


async def test_tenant_setting_reverts_on_rollback_and_never_leaks_between_tenants(
    pg_owner_url: str,
) -> None:
    engine = create_async_engine(pg_owner_url, pool_size=1, max_overflow=0)
    tenant_a, tenant_b = uuid4(), uuid4()
    try:
        with pytest.raises(RuntimeError, match="boom"):
            async with tenant_session(engine, tenant_a):
                raise RuntimeError("boom")
        async with engine.connect() as conn:
            after_rollback = (
                await conn.execute(text("SELECT current_setting('app.tenant_id', true)"))
            ).scalar_one()
            assert after_rollback in (None, "")
        async with tenant_session(engine, tenant_b) as session:
            inside = (
                await session.execute(text("SELECT current_setting('app.tenant_id', true)"))
            ).scalar_one()
            assert inside == str(tenant_b)
    finally:
        await engine.dispose()
