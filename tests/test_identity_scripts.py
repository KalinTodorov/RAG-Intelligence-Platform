"""Acceptance chain: setup_keys → seed → mint_token → authenticated API call.

Drives the real scripts as subprocesses against the testcontainer database and
verifies the minted tokens through seam 1, using the escaped single-line
JWT_PUBLIC_KEY exactly as docker compose would pass it.
"""

import asyncio
import os
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.config import Settings
from app.db.models import Document, Tenant
from app.main import create_app
from app.personas import PERSONAS, TENANT_A_ID, TENANT_B_ID, persona_claims

PROJECT_ROOT = Path(__file__).resolve().parents[1]

A_TITLE = "Script-chain tenant A document"
B_TITLE = "Script-chain tenant B document"


def run_script(name: str, *args: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / name), *args],
        cwd=PROJECT_ROOT,
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    return result.stdout


@pytest.fixture(scope="module")
def chain(tmp_path_factory: pytest.TempPathFactory, db_settings: Settings) -> Iterator[Path]:
    """Run setup_keys and seed (twice, proving idempotency); return the keys dir."""
    workdir = tmp_path_factory.mktemp("identity-chain")
    keys_dir = workdir / "keys"
    env_file = workdir / ".env"
    run_script("setup_keys.py", "--out-dir", str(keys_dir), "--env-file", str(env_file))
    assert (keys_dir / "jwt_private.pem").exists()
    assert (keys_dir / "jwt_public.pem").exists()

    seed_env = {
        "MIGRATION_DATABASE_URL": db_settings.migration_database_url,
        "APP_DB_PASSWORD": "rag_app",
    }
    run_script("seed.py", env=seed_env)
    run_script("seed.py", env=seed_env)

    async def _seed_documents() -> None:
        engine = create_async_engine(db_settings.migration_database_url)
        try:
            async with AsyncSession(engine) as session, session.begin():
                for tenant_id in (TENANT_A_ID, TENANT_B_ID):
                    exists = await session.get(Tenant, tenant_id)
                    assert exists is not None, "seed.py must create the demo tenants"
                session.add_all(
                    [
                        Document(
                            tenant_id=TENANT_A_ID,
                            title=A_TITLE,
                            content_hash=uuid4().hex + uuid4().hex,
                            visibility="tenant",
                        ),
                        Document(
                            tenant_id=TENANT_B_ID,
                            title=B_TITLE,
                            content_hash=uuid4().hex + uuid4().hex,
                            visibility="tenant",
                        ),
                    ]
                )
        finally:
            await engine.dispose()

    asyncio.run(_seed_documents())
    yield keys_dir


def public_key_from_env(chain: Path) -> str:
    env_file = chain.parent / ".env"
    escaped = next(
        line.removeprefix("JWT_PUBLIC_KEY=")
        for line in env_file.read_text(encoding="utf-8").splitlines()
        if line.startswith("JWT_PUBLIC_KEY=")
    )
    assert "\\n" in escaped  # single-line env form, as compose passes it
    return escaped


async def test_minted_persona_tokens_open_the_right_tenant_door(
    chain: Path, db_settings: Settings
) -> None:
    settings = db_settings.model_copy(update={"jwt_public_key": public_key_from_env(chain)})
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            for key, persona in PERSONAS.items():
                token = run_script(
                    "mint_token.py",
                    "--persona",
                    key,
                    "--private-key",
                    str(chain / "jwt_private.pem"),
                ).strip()
                response = await client.get(
                    "/v1/documents", headers={"Authorization": f"Bearer {token}"}
                )
                assert response.status_code == 200, f"persona {key} rejected"
                titles = {doc["title"] for doc in response.json()}
                if persona.tenant_id == TENANT_A_ID:
                    assert A_TITLE in titles
                    assert B_TITLE not in titles
                else:
                    assert B_TITLE in titles
                    assert A_TITLE not in titles


def test_persona_claims_match_the_seeded_persona() -> None:
    """The shared claim shape used by the mint CLI and the proof scripts."""
    persona = PERSONAS["insider"]
    claims = persona_claims("insider", ttl_hours=6)
    assert claims["sub"] == persona.sub
    assert claims["tenant_id"] == str(persona.tenant_id)
    assert claims["groups"] == list(persona.groups)
    assert claims["role"] == persona.role
    exp = claims["exp"]
    assert isinstance(exp, datetime)
    assert datetime.now(UTC) < exp <= datetime.now(UTC) + timedelta(hours=6)


async def test_mint_explicit_claims_token_works(chain: Path, db_settings: Settings) -> None:
    settings = db_settings.model_copy(update={"jwt_public_key": public_key_from_env(chain)})
    token = run_script(
        "mint_token.py",
        "--sub",
        "custom-user",
        "--tenant-id",
        str(TENANT_B_ID),
        "--groups",
        "research",
        "--private-key",
        str(chain / "jwt_private.pem"),
    ).strip()
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(
                "/v1/documents", headers={"Authorization": f"Bearer {token}"}
            )
    assert response.status_code == 200
    assert B_TITLE in {doc["title"] for doc in response.json()}
