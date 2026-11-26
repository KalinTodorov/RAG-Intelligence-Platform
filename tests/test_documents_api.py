"""Seam 1: GET /v1/documents — auth plus tenant scope AND per-document ACL.

RLS is tenant-only, so the endpoint must also apply the ACL predicate or
members would see restricted titles. The five seeded personas prove the chain.
"""

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import jwt
import pytest
from pytest import CaptureFixture
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.config import Settings
from app.db.models import Document, Tenant
from app.main import create_app
from app.personas import (
    DEMO_RESTRICTED_PRINCIPALS,
    PERSONAS,
    TENANT_A_ID,
    TENANT_A_NAME,
    TENANT_B_ID,
    TENANT_B_NAME,
)

A_PUBLIC_TITLE = "Alpha Capital 10-K"
A_RESTRICTED_TITLE = "Alpha confidential deal memo"
B_PUBLIC_TITLE = "Beta Partners filing"


@pytest.fixture(scope="module")
def demo_documents(db_settings: Settings) -> Iterator[None]:
    async def _seed() -> None:
        engine = create_async_engine(db_settings.migration_database_url)
        try:
            async with AsyncSession(engine) as session, session.begin():
                # Idempotent: the script-chain tests may have seeded these
                # tenants first (shared session database, fixed persona UUIDs).
                for tenant_id, name in (
                    (TENANT_A_ID, TENANT_A_NAME),
                    (TENANT_B_ID, TENANT_B_NAME),
                ):
                    await session.execute(
                        pg_insert(Tenant)
                        .values(id=tenant_id, name=name)
                        .on_conflict_do_nothing(index_elements=[Tenant.id])
                    )
                session.add_all(
                    [
                        Document(
                            tenant_id=TENANT_A_ID,
                            title=A_PUBLIC_TITLE,
                            content_hash="1" * 64,
                            visibility="tenant",
                            status="ready",
                        ),
                        Document(
                            tenant_id=TENANT_A_ID,
                            title=A_RESTRICTED_TITLE,
                            content_hash="2" * 64,
                            visibility="restricted",
                            allowed_principals=DEMO_RESTRICTED_PRINCIPALS,
                            status="ready",
                        ),
                        Document(
                            tenant_id=TENANT_B_ID,
                            title=B_PUBLIC_TITLE,
                            content_hash="3" * 64,
                            visibility="tenant",
                            status="ready",
                        ),
                    ]
                )
        finally:
            await engine.dispose()

    asyncio.run(_seed())
    yield


@pytest.fixture
def api_settings(db_settings: Settings, jwt_keypair: tuple[str, str]) -> Settings:
    return db_settings.model_copy(update={"jwt_public_key": jwt_keypair[1]})


def token_for(persona_key: str, private_pem: str, **overrides: object) -> str:
    persona = PERSONAS[persona_key]
    claims: dict[str, object] = {
        "sub": persona.sub,
        "tenant_id": str(persona.tenant_id),
        "groups": list(persona.groups),
        "role": persona.role,
        "exp": datetime.now(UTC) + timedelta(hours=1),
    }
    claims.update(overrides)
    return jwt.encode(claims, private_pem, algorithm="RS256")


@pytest.fixture
async def client(api_settings: Settings, demo_documents: None) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(api_settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


async def test_missing_token_returns_401(client: httpx.AsyncClient) -> None:
    response = await client.get("/v1/documents")
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "token_kind",
    ["garbage", "expired", "wrong-key", "missing-tenant"],
)
async def test_invalid_tokens_return_401(
    client: httpx.AsyncClient,
    jwt_keypair: tuple[str, str],
    make_keypair: Callable[[], tuple[str, str]],
    token_kind: str,
) -> None:
    private_pem, _ = jwt_keypair
    if token_kind == "garbage":
        token = "not.a.jwt"
    elif token_kind == "expired":
        token = token_for("member-a", private_pem, exp=datetime.now(UTC) - timedelta(seconds=1))
    elif token_kind == "wrong-key":
        other_private_pem, _ = make_keypair()
        token = token_for("member-a", other_private_pem)
    else:
        claims = {
            "sub": "member-a",
            "groups": ["research"],
            "role": "member",
            "exp": datetime.now(UTC) + timedelta(hours=1),
        }
        token = jwt.encode(claims, private_pem, algorithm="RS256")
    response = await client.get("/v1/documents", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


# Assertions are membership + absence, not exact-list equality: the session
# database is shared with the script-chain tests, which seed extra documents
# under the same fixed persona tenants. The security property is what must
# never appear, not the exact corpus size.


async def test_member_sees_tenant_wide_only(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    response = await client.get("/v1/documents", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    titles = {doc["title"] for doc in response.json()}
    assert A_PUBLIC_TITLE in titles
    assert A_RESTRICTED_TITLE not in titles
    assert B_PUBLIC_TITLE not in titles


async def test_insider_sees_restricted_too(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("insider", jwt_keypair[0])
    response = await client.get("/v1/documents", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    titles = {doc["title"] for doc in response.json()}
    assert {A_PUBLIC_TITLE, A_RESTRICTED_TITLE} <= titles
    assert B_PUBLIC_TITLE not in titles


async def test_outsider_never_sees_restricted_title(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("outsider", jwt_keypair[0])
    response = await client.get("/v1/documents", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert A_RESTRICTED_TITLE not in response.text
    titles = {doc["title"] for doc in response.json()}
    assert A_PUBLIC_TITLE in titles
    assert B_PUBLIC_TITLE not in titles


async def test_admin_is_still_principal_scoped(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    """Admin manages ACLs but retrieval/listing stays principal-based."""
    token = token_for("admin-a", jwt_keypair[0])
    response = await client.get("/v1/documents", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    titles = {doc["title"] for doc in response.json()}
    assert A_PUBLIC_TITLE in titles
    assert A_RESTRICTED_TITLE not in titles


async def test_tenant_b_sees_nothing_of_tenant_a(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("user-b", jwt_keypair[0])
    response = await client.get("/v1/documents", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    titles = {doc["title"] for doc in response.json()}
    assert B_PUBLIC_TITLE in titles
    assert A_PUBLIC_TITLE not in response.text
    assert A_RESTRICTED_TITLE not in response.text


async def test_unknown_tenant_gets_empty_list(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(uuid4()))
    response = await client.get("/v1/documents", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert response.json() == []


async def test_request_logs_carry_tenant_id_only_when_authenticated(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str], capsys: CaptureFixture[str]
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    authed = await client.get("/v1/documents", headers={"Authorization": f"Bearer {token}"})
    assert authed.status_code == 200
    anon = await client.get("/v1/documents")
    assert anon.status_code == 401

    entries = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.strip()]
    request_lines = [e for e in entries if e.get("event") == "http_request"]
    by_status = {e["status_code"]: e for e in request_lines}
    assert by_status[200].get("tenant_id") == str(TENANT_A_ID)
    assert by_status[200].get("request_id") == authed.headers["x-request-id"]
    assert "tenant_id" not in by_status[401]


async def test_document_summary_shape(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("insider", jwt_keypair[0])
    response = await client.get("/v1/documents", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    for doc in response.json():
        assert set(doc) == {"id", "title", "visibility", "status", "created_at"}
        assert doc["visibility"] in ("tenant", "restricted")
        assert doc["status"] in ("pending", "processing", "ready", "failed")
