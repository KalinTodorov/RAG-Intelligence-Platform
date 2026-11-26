"""Shared integration fixtures: one Postgres per session, image pins from compose.

Tests exercise exactly the stack a reviewer runs — docker-compose.yml is the
single source of truth for image versions.
"""

import asyncio
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import yaml
from alembic.config import Config
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy.ext.asyncio import create_async_engine
from testcontainers.postgres import PostgresContainer

from alembic import command
from app.config import Settings
from app.db.bootstrap import APP_DB_ROLE, ensure_app_role

PROJECT_ROOT = Path(__file__).resolve().parents[1]
APP_DB_PASSWORD = "rag_app"


def generate_keypair() -> tuple[str, str]:
    """(private_pem, public_pem) — tests mint tokens; the app only ever verifies."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_pem = (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    return private_pem, public_pem


@pytest.fixture(scope="session")
def jwt_keypair() -> tuple[str, str]:
    return generate_keypair()


@pytest.fixture(scope="session")
def make_keypair() -> Callable[[], tuple[str, str]]:
    """Factory for extra keypairs (e.g. wrong-signature attack tokens)."""
    return generate_keypair


@pytest.fixture(scope="session")
def compose_images() -> dict[str, str]:
    compose = yaml.safe_load((PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    return {
        name: service["image"]
        for name, service in compose["services"].items()
        if "image" in service
    }


@pytest.fixture(scope="session")
def pg_owner_url(compose_images: dict[str, str]) -> Iterator[str]:
    """Owner/superuser URL — the role migrations run as, never the app's role."""
    with PostgresContainer(compose_images["postgres"]) as pg:
        _, _, rest = pg.get_connection_url().partition("://")
        yield f"postgresql+asyncpg://{rest}"


@pytest.fixture(scope="session")
def db_settings(pg_owner_url: str) -> Iterator[Settings]:
    """Migrated database; the app connects as the non-owner role, like production."""

    async def _bootstrap() -> None:
        engine = create_async_engine(pg_owner_url)
        try:
            await ensure_app_role(engine, APP_DB_PASSWORD)
        finally:
            await engine.dispose()
        cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
        cfg.set_main_option("sqlalchemy.url", pg_owner_url)
        await asyncio.to_thread(command.upgrade, cfg, "head")

    asyncio.run(_bootstrap())
    _, _, rest = pg_owner_url.partition("://")
    credentials, _, dbname = rest.rpartition("/")
    _, _, host_port = credentials.partition("@")
    yield Settings(
        database_url=f"postgresql+asyncpg://{APP_DB_ROLE}:{APP_DB_PASSWORD}@{host_port}/{dbname}",
        migration_database_url=pg_owner_url,
    )
