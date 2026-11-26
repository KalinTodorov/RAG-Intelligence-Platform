"""Ensure the dedicated non-owner app role exists before migrations grant to it.

Migrations run as the OWNER role; the application connects as APP_DB_ROLE,
which owns nothing and is neither superuser nor BYPASSRLS — so FORCE ROW LEVEL
SECURITY applies to every query the app makes. Run as the owner:

    python -m app.db.bootstrap
"""

import asyncio

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.config import Settings

logger = structlog.get_logger()

APP_DB_ROLE = "rag_app"


async def ensure_app_role(engine: AsyncEngine, password: str) -> None:
    # CREATE/ALTER ROLE are utility statements: no bind parameters, so the
    # password is quoted literally (standard_conforming_strings is on).
    quoted_password = password.replace("'", "''")
    async with engine.begin() as conn:
        exists = (
            await conn.execute(
                text("SELECT 1 FROM pg_roles WHERE rolname = :role"), {"role": APP_DB_ROLE}
            )
        ).scalar_one_or_none()
        if exists is None:
            await conn.execute(
                text(f"CREATE ROLE {APP_DB_ROLE} LOGIN PASSWORD '{quoted_password}'")
            )
            logger.info("app_role_created", role=APP_DB_ROLE)
        else:
            await conn.execute(text(f"ALTER ROLE {APP_DB_ROLE} LOGIN PASSWORD '{quoted_password}'"))


async def _main() -> None:
    settings = Settings()
    if not settings.migration_database_url:
        logger.warning(
            "migration_url_fallback",
            detail="MIGRATION_DATABASE_URL unset; using DATABASE_URL (must be the owner role)",
        )
    engine = create_async_engine(settings.migration_database_url or settings.database_url)
    try:
        await ensure_app_role(engine, settings.app_db_password)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(_main())
