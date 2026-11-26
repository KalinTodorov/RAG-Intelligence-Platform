"""Seam 1 integration: readiness against real Postgres, Redis, and S3 (testcontainers).

Image pins come from docker-compose.yml via the shared conftest fixtures; the
database is migrated and the app connects as the non-owner role, like production.
"""

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import Settings
from app.main import create_app


async def test_readyz_reports_healthy_stack(stack_settings: Settings) -> None:
    app = create_app(stack_settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["checks"] == {"database": "ok", "redis": "ok", "object_store": "ok"}


@pytest.mark.parametrize(
    ("field", "bad_url", "check_name"),
    [
        ("database_url", "postgresql+asyncpg://test:test@127.0.0.1:1/test", "database"),
        ("redis_url", "redis://127.0.0.1:1/0", "redis"),
        ("s3_endpoint_url", "http://127.0.0.1:1", "object_store"),
    ],
)
async def test_readyz_reports_unhealthy_when_dependency_down(
    stack_settings: Settings, field: str, bad_url: str, check_name: str
) -> None:
    settings = stack_settings.model_copy(update={field: bad_url})
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get("/readyz")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unhealthy"
    assert body["checks"][check_name] == "unavailable"
    assert all(ok == "ok" for name, ok in body["checks"].items() if name != check_name)


async def test_pgvector_meets_minimum_version(db_settings: Settings) -> None:
    # Infrastructure capability check on the pinned image (ticket acceptance),
    # not a behavior test — the seam-4 reservation is about RLS behavior tests.
    engine = create_async_engine(db_settings.migration_database_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            version = (
                await conn.execute(
                    text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
                )
            ).scalar_one()
    finally:
        await engine.dispose()
    major, minor = (int(part) for part in str(version).split(".")[:2])
    assert (major, minor) >= (0, 8)
