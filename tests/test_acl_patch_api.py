"""Seam 1: PATCH /v1/documents/{id}/acl — live grant/revoke (ticket 08).

Real Postgres + Redis + SeaweedFS (testcontainers), deterministic fake
providers. The corpus lives under a DEDICATED tenant so ACL mutations never
pollute other modules' persona-tenant assertions. The restricted fixture has
three heading-delimited sections → three chunks, so "every chunk updates" is
provable through queries alone. Mutating tests end where they started
(revoked), keeping the module corpus order-independent.
"""

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.config import Settings
from app.db.models import Tenant
from app.personas import TENANT_B_ID
from app.worker import ingest_document
from tests.conftest import app_client, post_upload, token_for, worker_ctx

TENANT_ACL = uuid4()

RESTRICTED_TEXT = (
    b"# Valuation\n"
    b"The merger target valuation is nine billion dollars. Exclusivity expires in March.\n"
    b"\f\n"
    b"# Escrow\n"
    b"The escrow arrangement holds five percent of the consideration for eighteen months.\n"
    b"\f\n"
    b"# Integration\n"
    b"The integration plan assumes the Dublin office closes before the winter holidays.\n"
)

MERGER_QUESTION = "What is the merger target valuation?"
ESCROW_QUESTION = "What percent of the consideration does the escrow arrangement hold?"
DUBLIN_QUESTION = "Which office closes before the winter holidays?"

# FakeLLM quotes the highest-keyword sentence verbatim; a heading carries no
# terminal punctuation, so it stays attached to the section's first sentence.
MERGER_QUOTE = "Valuation\n\nThe merger target valuation is nine billion dollars."
ESCROW_QUOTE = (
    "Escrow\n\nThe escrow arrangement holds five percent of the consideration for eighteen months."
)
DUBLIN_QUOTE = (
    "Integration\n\nThe integration plan assumes the Dublin office closes before the winter"
    " holidays."
)

DOC_TITLE = "Confidential deal memo"
INITIAL_PRINCIPALS = ["group:deal-confidential"]
GRANT_BODY = {
    "visibility": "restricted",
    "allowed_principals": [*INITIAL_PRINCIPALS, "user:outsider"],
}
REVOKE_BODY = {"visibility": "restricted", "allowed_principals": INITIAL_PRINCIPALS}


@dataclass(frozen=True)
class AclCorpus:
    settings: Settings
    document_id: UUID

    @property
    def acl_url(self) -> str:
        return f"/v1/documents/{self.document_id}/acl"


@pytest.fixture(scope="module")
def acl_corpus(
    stack_settings: Settings, jwt_keypair: tuple[str, str], tenants: None
) -> Iterator[AclCorpus]:
    settings = stack_settings.model_copy(
        update={"jwt_public_key": jwt_keypair[1], "provider_mode": "fake"}
    )

    async def _setup() -> AclCorpus:
        owner = create_async_engine(settings.migration_database_url)
        try:
            async with AsyncSession(owner) as session, session.begin():
                session.add(Tenant(id=TENANT_ACL, name="ACL tenant"))
        finally:
            await owner.dispose()

        async with app_client(settings) as client:
            admin = token_for("admin-a", jwt_keypair[0], tenant_id=str(TENANT_ACL))
            upload = await post_upload(
                client,
                admin,
                content=RESTRICTED_TEXT,
                filename="deal-memo.txt",
                title=DOC_TITLE,
                visibility="restricted",
                allowed_principals=",".join(INITIAL_PRINCIPALS),
            )
            assert upload.status_code == 202
            engine = create_async_engine(settings.database_url)
            try:
                await ingest_document(worker_ctx(engine, settings), upload.json()["job_id"])
            finally:
                await engine.dispose()
        return AclCorpus(settings=settings, document_id=UUID(upload.json()["document_id"]))

    yield asyncio.run(_setup())


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def ask(client: httpx.AsyncClient, token: str, question: str) -> httpx.Response:
    return await client.post("/v1/query", json={"question": question}, headers=auth(token))


async def test_grant_and_revoke_change_the_very_next_answer(
    acl_corpus: AclCorpus, jwt_keypair: tuple[str, str]
) -> None:
    """The headline demo: outsider abstains → admin grants the outsider's
    principal → the same question returns a cited answer → admin revokes →
    abstention returns. No re-ingestion anywhere in the sequence."""
    outsider = token_for("outsider", jwt_keypair[0], tenant_id=str(TENANT_ACL))
    insider = token_for("insider", jwt_keypair[0], tenant_id=str(TENANT_ACL))
    member = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_ACL))
    admin = token_for("admin-a", jwt_keypair[0], tenant_id=str(TENANT_ACL))

    async with app_client(acl_corpus.settings) as client:
        before = await ask(client, outsider, MERGER_QUESTION)
        assert before.status_code == 200
        assert before.json()["abstained"] is True
        assert before.json()["citations"] == []
        assert "nine billion" not in before.json()["answer"]
        listing = await client.get("/v1/documents", headers=auth(outsider))
        assert DOC_TITLE not in {doc["title"] for doc in listing.json()}

        grant = await client.patch(acl_corpus.acl_url, json=GRANT_BODY, headers=auth(admin))
        assert grant.status_code == 200
        assert grant.json() == {
            "document_id": str(acl_corpus.document_id),
            "visibility": "restricted",
            "allowed_principals": GRANT_BODY["allowed_principals"],
        }

        after = await ask(client, outsider, MERGER_QUESTION)
        assert after.status_code == 200
        body = after.json()
        assert body["abstained"] is False
        (citation,) = body["citations"]
        assert citation["document_id"] == str(acl_corpus.document_id)
        assert citation["title"] == DOC_TITLE
        assert citation["quote"] == MERGER_QUOTE
        assert (citation["page_start"], citation["page_end"]) == (1, 1)
        listing = await client.get("/v1/documents", headers=auth(outsider))
        assert DOC_TITLE in {doc["title"] for doc in listing.json()}

        # The grant is additive and principal-specific: the insider keeps
        # access, a member without the principal still abstains.
        assert (await ask(client, insider, MERGER_QUESTION)).json()["abstained"] is False
        assert (await ask(client, member, MERGER_QUESTION)).json()["abstained"] is True

        revoke = await client.patch(acl_corpus.acl_url, json=REVOKE_BODY, headers=auth(admin))
        assert revoke.status_code == 200
        assert revoke.json()["allowed_principals"] == INITIAL_PRINCIPALS
        revoked = await ask(client, outsider, MERGER_QUESTION)
        assert revoked.status_code == 200
        assert revoked.json()["abstained"] is True
        assert revoked.json()["citations"] == []
        listing = await client.get("/v1/documents", headers=auth(outsider))
        assert DOC_TITLE not in {doc["title"] for doc in listing.json()}


@pytest.mark.parametrize("persona", ["member-a", "outsider", "insider"])
async def test_non_admin_patch_is_403_and_changes_nothing(
    acl_corpus: AclCorpus, jwt_keypair: tuple[str, str], persona: str
) -> None:
    """Role gates the endpoint, not document access: the insider can READ the
    memo but still cannot manage its ACL."""
    token = token_for(persona, jwt_keypair[0], tenant_id=str(TENANT_ACL))
    outsider = token_for("outsider", jwt_keypair[0], tenant_id=str(TENANT_ACL))
    async with app_client(acl_corpus.settings) as client:
        response = await client.patch(acl_corpus.acl_url, json=GRANT_BODY, headers=auth(token))
        assert response.status_code == 403
        after = await ask(client, outsider, MERGER_QUESTION)
        assert after.json()["abstained"] is True


async def test_member_patch_of_unknown_document_is_still_403(
    acl_corpus: AclCorpus, jwt_keypair: tuple[str, str]
) -> None:
    """The role gate runs before any lookup: no existence oracle for members."""
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_ACL))
    async with app_client(acl_corpus.settings) as client:
        response = await client.patch(
            f"/v1/documents/{uuid4()}/acl", json=GRANT_BODY, headers=auth(token)
        )
    assert response.status_code == 403


async def test_patch_requires_a_valid_token(
    acl_corpus: AclCorpus, jwt_keypair: tuple[str, str]
) -> None:
    async with app_client(acl_corpus.settings) as client:
        missing = await client.patch(acl_corpus.acl_url, json=GRANT_BODY)
        invalid = await client.patch(acl_corpus.acl_url, json=GRANT_BODY, headers=auth("not.a.jwt"))
    assert missing.status_code == invalid.status_code == 401


async def test_admin_patch_of_unknown_document_is_404(
    acl_corpus: AclCorpus, jwt_keypair: tuple[str, str]
) -> None:
    admin = token_for("admin-a", jwt_keypair[0], tenant_id=str(TENANT_ACL))
    async with app_client(acl_corpus.settings) as client:
        response = await client.patch(
            f"/v1/documents/{uuid4()}/acl", json=GRANT_BODY, headers=auth(admin)
        )
    assert response.status_code == 404


async def test_cross_tenant_admin_patch_is_404_and_changes_nothing(
    acl_corpus: AclCorpus, jwt_keypair: tuple[str, str]
) -> None:
    foreign_admin = token_for("admin-a", jwt_keypair[0], tenant_id=str(TENANT_B_ID))
    outsider = token_for("outsider", jwt_keypair[0], tenant_id=str(TENANT_ACL))
    async with app_client(acl_corpus.settings) as client:
        response = await client.patch(
            acl_corpus.acl_url, json=GRANT_BODY, headers=auth(foreign_admin)
        )
        assert response.status_code == 404
        after = await ask(client, outsider, MERGER_QUESTION)
        assert after.json()["abstained"] is True


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"allowed_principals": ["user:outsider"]},
        {"visibility": "restricted"},
        {"visibility": "restricted", "allowed_principals": []},
        {"visibility": "restricted", "allowed_principals": ["", "   "]},
        {"visibility": "public"},
        {"visibility": "tenant", "allowed_principals": "group:deal-confidential"},
    ],
    ids=[
        "empty",
        "missing-visibility",
        "restricted-no-principals",
        "restricted-empty-list",
        "restricted-blank-principals",
        "unknown-visibility",
        "principals-not-a-list",
    ],
)
async def test_invalid_acl_body_is_422_and_changes_nothing(
    acl_corpus: AclCorpus, jwt_keypair: tuple[str, str], body: dict[str, object]
) -> None:
    """Validation mirrors the upload rules: restricted requires principals."""
    admin = token_for("admin-a", jwt_keypair[0], tenant_id=str(TENANT_ACL))
    outsider = token_for("outsider", jwt_keypair[0], tenant_id=str(TENANT_ACL))
    async with app_client(acl_corpus.settings) as client:
        response = await client.patch(acl_corpus.acl_url, json=body, headers=auth(admin))
        assert response.status_code == 422
        after = await ask(client, outsider, MERGER_QUESTION)
        assert after.json()["abstained"] is True


async def test_principals_are_stripped_like_upload(
    acl_corpus: AclCorpus, jwt_keypair: tuple[str, str]
) -> None:
    admin = token_for("admin-a", jwt_keypair[0], tenant_id=str(TENANT_ACL))
    outsider = token_for("outsider", jwt_keypair[0], tenant_id=str(TENANT_ACL))
    async with app_client(acl_corpus.settings) as client:
        grant = await client.patch(
            acl_corpus.acl_url,
            json={
                "visibility": "restricted",
                "allowed_principals": [" group:deal-confidential ", " user:outsider ", ""],
            },
            headers=auth(admin),
        )
        assert grant.status_code == 200
        assert grant.json()["allowed_principals"] == GRANT_BODY["allowed_principals"]
        after = await ask(client, outsider, MERGER_QUESTION)
        assert after.json()["abstained"] is False
        revoke = await client.patch(acl_corpus.acl_url, json=REVOKE_BODY, headers=auth(admin))
        assert revoke.status_code == 200


# Each question's answer lives in a different heading-delimited section, so
# the three chunks are independent witnesses of the ACL update.
SECTION_CASES = [
    (MERGER_QUESTION, MERGER_QUOTE, 1),
    (ESCROW_QUESTION, ESCROW_QUOTE, 2),
    (DUBLIN_QUESTION, DUBLIN_QUOTE, 3),
]


async def test_grant_and_revoke_reach_every_chunk_not_just_the_first(
    acl_corpus: AclCorpus, jwt_keypair: tuple[str, str]
) -> None:
    outsider = token_for("outsider", jwt_keypair[0], tenant_id=str(TENANT_ACL))
    admin = token_for("admin-a", jwt_keypair[0], tenant_id=str(TENANT_ACL))
    async with app_client(acl_corpus.settings) as client:
        grant = await client.patch(acl_corpus.acl_url, json=GRANT_BODY, headers=auth(admin))
        assert grant.status_code == 200
        chunk_ids: set[str] = set()
        for question, quote, page in SECTION_CASES:
            response = await ask(client, outsider, question)
            assert response.status_code == 200
            body = response.json()
            assert body["abstained"] is False, question
            (citation,) = body["citations"]
            assert citation["document_id"] == str(acl_corpus.document_id)
            assert citation["quote"] == quote
            assert citation["page_start"] == citation["page_end"] == page
            chunk_ids.add(citation["chunk_id"])
        assert len(chunk_ids) == len(SECTION_CASES)

        revoke = await client.patch(acl_corpus.acl_url, json=REVOKE_BODY, headers=auth(admin))
        assert revoke.status_code == 200
        for question, _, _ in SECTION_CASES:
            response = await ask(client, outsider, question)
            assert response.json()["abstained"] is True, question
            assert response.json()["citations"] == []


async def test_visibility_flip_to_tenant_opens_the_document_to_every_member(
    acl_corpus: AclCorpus, jwt_keypair: tuple[str, str]
) -> None:
    member = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_ACL))
    admin = token_for("admin-a", jwt_keypair[0], tenant_id=str(TENANT_ACL))
    async with app_client(acl_corpus.settings) as client:
        before = await ask(client, member, MERGER_QUESTION)
        assert before.json()["abstained"] is True

        flip = await client.patch(
            acl_corpus.acl_url, json={"visibility": "tenant"}, headers=auth(admin)
        )
        assert flip.status_code == 200
        assert flip.json() == {
            "document_id": str(acl_corpus.document_id),
            "visibility": "tenant",
            "allowed_principals": [],
        }
        after = await ask(client, member, MERGER_QUESTION)
        assert after.json()["abstained"] is False
        assert after.json()["citations"][0]["quote"] == MERGER_QUOTE

        back = await client.patch(acl_corpus.acl_url, json=REVOKE_BODY, headers=auth(admin))
        assert back.status_code == 200
        revoked = await ask(client, member, MERGER_QUESTION)
        assert revoked.json()["abstained"] is True
        assert revoked.json()["citations"] == []
