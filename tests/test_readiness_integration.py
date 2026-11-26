"""Seam 1 integration: readiness against real Postgres, Redis, and S3 (testcontainers)."""

import time
from collections.abc import Iterator

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from testcontainers.core.container import DockerContainer
from testcontainers.postgres import PostgresContainer
from testcontainers.redis import RedisContainer

from app.config import Settings
from app.main import create_app

POSTGRES_IMAGE = "pgvector/pgvector:0.8.0-pg16"
REDIS_IMAGE = "redis:7.4-alpine"
SEAWEEDFS_IMAGE = "chrislusf/seaweedfs:4.55"


def _wait_for_s3(endpoint_url: str, timeout_s: float = 120.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            httpx.get(endpoint_url + "/", timeout=2.0)
            return
        except httpx.TransportError:
            time.sleep(0.5)
    raise TimeoutError(f"S3 store at {endpoint_url} did not become ready")


@pytest.fixture(scope="session")
def stack_settings() -> Iterator[Settings]:
    with (
        PostgresContainer(POSTGRES_IMAGE) as pg,
        RedisContainer(REDIS_IMAGE) as redis,
        DockerContainer(SEAWEEDFS_IMAGE)
        .with_command("server -s3 -dir=/data")
        .with_exposed_ports(8333) as s3,
    ):
        s3_endpoint = f"http://{s3.get_container_host_ip()}:{s3.get_exposed_port(8333)}"
        _wait_for_s3(s3_endpoint)
        _, _, pg_rest = pg.get_connection_url().partition("://")
        yield Settings(
            database_url=f"postgresql+asyncpg://{pg_rest}",
            redis_url=f"redis://{redis.get_container_host_ip()}:{redis.get_exposed_port(6379)}/0",
            s3_endpoint_url=s3_endpoint,
        )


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


async def test_pgvector_meets_minimum_version(stack_settings: Settings) -> None:
    engine = create_async_engine(stack_settings.database_url)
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
