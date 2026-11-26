"""Seed the demo: migrate as owner, ensure the app role, upsert two tenants.

Usage:
    uv run python scripts/seed.py

Environment: MIGRATION_DATABASE_URL (owner role) or DATABASE_URL; APP_DB_PASSWORD.
Idempotent — safe to re-run. Personas are JWT claim sets (app/personas.py), not
database rows; mint their tokens with scripts/mint_token.py --persona <key>.
"""

import asyncio
import sys
from pathlib import Path

from alembic.config import Config
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from alembic import command
from app.config import Settings
from app.db.bootstrap import ensure_app_role
from app.db.models import Tenant
from app.personas import PERSONAS, TENANT_A_ID, TENANT_A_NAME, TENANT_B_ID, TENANT_B_NAME

PROJECT_ROOT = Path(__file__).resolve().parents[1]


async def seed(settings: Settings) -> None:
    owner_url = settings.migration_database_url or settings.database_url
    if not settings.migration_database_url:
        print(
            "warning: MIGRATION_DATABASE_URL unset; falling back to DATABASE_URL — "
            "seeding must run as the owner role",
            file=sys.stderr,
        )
    engine = create_async_engine(owner_url)
    try:
        await ensure_app_role(engine, settings.app_db_password)
    finally:
        await engine.dispose()

    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", owner_url)
    await asyncio.to_thread(command.upgrade, cfg, "head")

    engine = create_async_engine(owner_url)
    try:
        async with AsyncSession(engine) as session, session.begin():
            for tenant_id, name in ((TENANT_A_ID, TENANT_A_NAME), (TENANT_B_ID, TENANT_B_NAME)):
                stmt = (
                    insert(Tenant)
                    .values(id=tenant_id, name=name)
                    .on_conflict_do_update(index_elements=[Tenant.id], set_={"name": name})
                )
                await session.execute(stmt)
    finally:
        await engine.dispose()

    print("Seeded tenants:")
    print(f"  {TENANT_A_NAME}: {TENANT_A_ID}")
    print(f"  {TENANT_B_NAME}: {TENANT_B_ID}")
    print("Personas (mint: uv run python scripts/mint_token.py --persona <key>):")
    for persona in PERSONAS.values():
        print(
            f"  {persona.key:<10} {persona.label:<28} role={persona.role:<6} "
            f"groups={','.join(persona.groups)}"
        )


if __name__ == "__main__":
    asyncio.run(seed(Settings()))
