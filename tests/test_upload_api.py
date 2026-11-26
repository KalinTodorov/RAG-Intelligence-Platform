"""Seam 1: POST /v1/documents upload tracer and GET /v1/jobs/{id} visibility.

Real Postgres + Redis + SeaweedFS (testcontainers); the worker is exercised
through the queue (burst ARQ worker) and, for intermediate states, at seam 2
in test_ingest_worker.py.
"""

import asyncio
import hashlib
from uuid import UUID, uuid4

import httpx
import pytest
from arq.connections import RedisSettings
from arq.worker import create_worker
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app import worker as worker_module
from app.config import S3_IO_TIMEOUT_S, Settings
from app.db.models import Document
from app.object_store import s3_client
from app.personas import TENANT_A_ID
from app.providers import FakeEmbedder
from app.worker import WorkerSettings
from tests.conftest import PROJECT_ROOT, app_client, post_upload, token_for


async def test_upload_returns_202_pending_with_ids(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    response = await post_upload(client, token, content=b"alpha ten-k text", filename="filing.txt")
    assert response.status_code == 202
    body = response.json()
    assert set(body) == {"document_id", "job_id", "status"}
    assert body["status"] == "pending"
    document_id, job_id = UUID(body["document_id"]), UUID(body["job_id"])

    headers = {"Authorization": f"Bearer {token}"}
    job = await client.get(f"/v1/jobs/{job_id}", headers=headers)
    assert job.status_code == 200
    assert job.json()["status"] == "pending"
    assert job.json()["document_id"] == str(document_id)

    listing = await client.get("/v1/documents", headers=headers)
    assert listing.status_code == 200
    assert str(document_id) in {doc["id"] for doc in listing.json()}


async def test_raw_file_lands_in_object_store_keyed_by_tenant_and_document(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str], upload_settings: Settings
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    content = b"raw filing bytes " + uuid4().hex.encode()
    response = await post_upload(client, token, content=content, filename="filing.txt")
    assert response.status_code == 202
    document_id = response.json()["document_id"]

    key = f"{TENANT_A_ID}/{document_id}.txt"
    async with s3_client(upload_settings, timeout_s=S3_IO_TIMEOUT_S) as s3:
        obj = await s3.get_object(Bucket=upload_settings.s3_bucket, Key=key)
        stored = await obj["Body"].read()
    assert stored == content


@pytest.mark.parametrize("filename", ["malware.exe", "noextension", "data.csv", "photo.png"])
async def test_unsupported_type_returns_415(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str], filename: str
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    response = await post_upload(client, token, filename=filename)
    assert response.status_code == 415


async def test_real_multimb_10k_passes_the_default_upload_cap(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    """Ticket 10: MAX_UPLOAD_MB admits real 10-K HTML, not just toy memos."""
    filing = PROJECT_ROOT / "tests" / "fixtures" / "filings" / "aapl-20240928.htm"
    content = filing.read_bytes()
    assert len(content) > 1024 * 1024  # a real multi-MB filing, not a stub
    token = token_for("member-a", jwt_keypair[0])
    response = await post_upload(client, token, content=content, filename=filing.name)
    assert response.status_code == 202


async def test_oversize_returns_413_and_limit_boundary_accepted(
    upload_settings: Settings, jwt_keypair: tuple[str, str]
) -> None:
    settings = upload_settings.model_copy(update={"max_upload_mb": 1})
    async with app_client(settings) as c:
        token = token_for("member-a", jwt_keypair[0])
        oversize = await post_upload(c, token, content=b"x" * (1024 * 1024 + 1))
        assert oversize.status_code == 413
        at_limit = await post_upload(c, token, content=b"y" * (1024 * 1024))
        assert at_limit.status_code == 202


@pytest.mark.parametrize("principals", [None, "", "  ,  "])
async def test_restricted_without_principals_returns_422(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str], principals: str | None
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    fields = {"visibility": "restricted"}
    if principals is not None:
        fields["allowed_principals"] = principals
    response = await post_upload(client, token, **fields)
    assert response.status_code == 422


@pytest.mark.parametrize("persona", ["member-a", "admin-a"])
async def test_member_and_admin_may_upload(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str], persona: str
) -> None:
    token = token_for(persona, jwt_keypair[0])
    response = await post_upload(client, token)
    assert response.status_code == 202


async def test_upload_requires_auth(client: httpx.AsyncClient) -> None:
    response = await client.post("/v1/documents", files={"file": ("memo.txt", b"unauthenticated")})
    assert response.status_code == 401


async def test_restricted_upload_sets_acl_and_title_defaults_to_filename(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("insider", jwt_keypair[0])
    response = await post_upload(
        client,
        token,
        filename="deal-memo.txt",
        visibility="restricted",
        allowed_principals="group:deal-confidential",
    )
    assert response.status_code == 202
    listing = await client.get("/v1/documents", headers={"Authorization": f"Bearer {token}"})
    doc = next(d for d in listing.json() if d["id"] == response.json()["document_id"])
    assert doc["title"] == "deal-memo.txt"
    assert doc["visibility"] == "restricted"

    outsider = token_for("outsider", jwt_keypair[0])
    outsider_listing = await client.get(
        "/v1/documents", headers={"Authorization": f"Bearer {outsider}"}
    )
    assert "deal-memo.txt" not in {d["title"] for d in outsider_listing.json()}


# --- Jobs endpoint: no RLS on ingestion_jobs, so tenant + visibility are explicit ---


async def test_job_status_shape_and_auth(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    response = await post_upload(client, token)
    job_id = response.json()["job_id"]
    job = await client.get(f"/v1/jobs/{job_id}", headers={"Authorization": f"Bearer {token}"})
    assert job.status_code == 200
    body = job.json()
    assert set(body) == {
        "id",
        "document_id",
        "status",
        "attempts",
        "error",
        "trace_id",
        "created_at",
        "updated_at",
    }
    assert body["attempts"] == 0
    assert body["error"] is None
    assert body["trace_id"] is None  # no processing attempt yet
    anon = await client.get(f"/v1/jobs/{job_id}")
    assert anon.status_code == 401


@pytest.mark.parametrize("persona", ["outsider", "admin-a", "user-b"])
async def test_unauthorized_restricted_job_is_indistinguishable_404(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str], persona: str
) -> None:
    insider = token_for("insider", jwt_keypair[0])
    response = await post_upload(
        client,
        insider,
        visibility="restricted",
        allowed_principals="group:deal-confidential",
    )
    job_id = response.json()["job_id"]
    token = token_for(persona, jwt_keypair[0])
    job = await client.get(f"/v1/jobs/{job_id}", headers={"Authorization": f"Bearer {token}"})
    assert job.status_code == 404
    missing = await client.get(f"/v1/jobs/{uuid4()}", headers={"Authorization": f"Bearer {token}"})
    assert job.json() == missing.json()


async def test_cross_tenant_job_is_404_even_for_tenant_wide_document(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    token_a = token_for("member-a", jwt_keypair[0])
    response = await post_upload(client, token_a)
    job_id = response.json()["job_id"]
    token_b = token_for("user-b", jwt_keypair[0])
    job = await client.get(f"/v1/jobs/{job_id}", headers={"Authorization": f"Bearer {token_b}"})
    assert job.status_code == 404


async def test_insider_sees_restricted_job(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("insider", jwt_keypair[0])
    response = await post_upload(
        client, token, visibility="restricted", allowed_principals="group:deal-confidential"
    )
    job = await client.get(
        f"/v1/jobs/{response.json()['job_id']}", headers={"Authorization": f"Bearer {token}"}
    )
    assert job.status_code == 200


# --- Dedup: per-tenant SHA-256, authorized-only reuse, never widens an ACL ---


async def test_authorized_duplicate_reuses_existing_document(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    content = uuid4().hex.encode()
    first = await post_upload(client, token, content=content, title="first title")
    assert first.status_code == 202
    second = await post_upload(client, token, content=content, title="second title")
    assert second.status_code == 202
    assert second.json()["document_id"] == first.json()["document_id"]
    assert second.json()["job_id"] == first.json()["job_id"]

    listing = await client.get("/v1/documents", headers={"Authorization": f"Bearer {token}"})
    docs = [d for d in listing.json() if d["id"] == first.json()["document_id"]]
    assert len(docs) == 1
    assert docs[0]["title"] == "first title"


async def test_unauthorized_duplicate_gets_generic_409_without_acl_change(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    content = uuid4().hex.encode()
    secret_title = f"secret-deal-{uuid4().hex[:8]}"
    insider = token_for("insider", jwt_keypair[0])
    first = await post_upload(
        client,
        insider,
        content=content,
        title=secret_title,
        visibility="restricted",
        allowed_principals="group:deal-confidential",
    )
    assert first.status_code == 202
    document_id = first.json()["document_id"]

    outsider = token_for("outsider", jwt_keypair[0])
    duplicate = await post_upload(client, outsider, content=content, title="outsider title")
    assert duplicate.status_code == 409
    assert document_id not in duplicate.text
    assert secret_title not in duplicate.text

    # No new document, and the restricted ACL was not widened: the outsider
    # still cannot see the title, the insider still can.
    outsider_listing = await client.get(
        "/v1/documents", headers={"Authorization": f"Bearer {outsider}"}
    )
    outsider_titles = {d["title"] for d in outsider_listing.json()}
    assert secret_title not in outsider_titles
    assert "outsider title" not in outsider_titles
    insider_listing = await client.get(
        "/v1/documents", headers={"Authorization": f"Bearer {insider}"}
    )
    assert secret_title in {d["title"] for d in insider_listing.json()}


async def test_authorized_reuse_never_widens_acl(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    content = uuid4().hex.encode()
    title = f"restricted-{uuid4().hex[:8]}"
    insider = token_for("insider", jwt_keypair[0])
    first = await post_upload(
        client,
        insider,
        content=content,
        title=title,
        visibility="restricted",
        allowed_principals="group:deal-confidential",
    )
    assert first.status_code == 202
    reuse = await post_upload(client, insider, content=content, visibility="tenant")
    assert reuse.status_code == 202
    assert reuse.json()["document_id"] == first.json()["document_id"]

    outsider = token_for("outsider", jwt_keypair[0])
    listing = await client.get("/v1/documents", headers={"Authorization": f"Bearer {outsider}"})
    assert title not in {d["title"] for d in listing.json()}


async def test_same_content_in_other_tenant_is_not_a_duplicate(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    content = uuid4().hex.encode()
    token_a = token_for("member-a", jwt_keypair[0])
    token_b = token_for("user-b", jwt_keypair[0])
    first = await post_upload(client, token_a, content=content)
    second = await post_upload(client, token_b, content=content)
    assert first.status_code == 202
    assert second.status_code == 202
    assert second.json()["document_id"] != first.json()["document_id"]


async def test_authorized_reuse_of_jobless_document_creates_a_job(
    upload_settings: Settings, jwt_keypair: tuple[str, str]
) -> None:
    content = uuid4().hex.encode()
    document_id = uuid4()
    engine = create_async_engine(upload_settings.migration_database_url)
    try:
        async with AsyncSession(engine) as session, session.begin():
            session.add(
                Document(
                    id=document_id,
                    tenant_id=TENANT_A_ID,
                    title="pre-existing",
                    content_hash=hashlib.sha256(content).hexdigest(),
                    visibility="tenant",
                    status="ready",
                )
            )
    finally:
        await engine.dispose()

    token = token_for("member-a", jwt_keypair[0])
    async with app_client(upload_settings) as c:
        response = await post_upload(c, token, content=content)
        assert response.status_code == 202
        body = response.json()
        assert body["document_id"] == str(document_id)
        assert body["status"] == "pending"
        job = await c.get(
            f"/v1/jobs/{body['job_id']}", headers={"Authorization": f"Bearer {token}"}
        )
        assert job.status_code == 200
        assert job.json()["document_id"] == str(document_id)


async def test_upload_returns_503_when_queue_unavailable(
    upload_settings: Settings, jwt_keypair: tuple[str, str]
) -> None:
    settings = upload_settings.model_copy(update={"redis_url": "redis://127.0.0.1:1/0"})
    async with app_client(settings) as c:
        token = token_for("member-a", jwt_keypair[0])
        response = await post_upload(c, token)
        assert response.status_code == 503


async def test_reupload_recovers_a_job_stranded_by_queue_failure(
    upload_settings: Settings, jwt_keypair: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    headers = {"Authorization": f"Bearer {token}"}
    content = uuid4().hex.encode()
    broken = upload_settings.model_copy(update={"redis_url": "redis://127.0.0.1:1/0"})
    async with app_client(broken) as c:
        first = await post_upload(c, token, content=content)
        assert first.status_code == 503

    # Re-upload with a healthy queue: the stranded pending job is re-enqueued
    # and the worker drives it to ready.
    async with app_client(upload_settings) as c:
        second = await post_upload(c, token, content=content)
        assert second.status_code == 202
        job_id = second.json()["job_id"]
        assert second.json()["status"] == "pending"

    monkeypatch.setenv("DATABASE_URL", upload_settings.database_url)
    monkeypatch.setenv("REDIS_URL", upload_settings.redis_url)
    monkeypatch.setenv("S3_ENDPOINT_URL", upload_settings.s3_endpoint_url)
    monkeypatch.setattr(worker_module, "OllamaProvider", lambda settings: FakeEmbedder())
    worker = create_worker(
        WorkerSettings,
        burst=True,
        redis_settings=RedisSettings.from_dsn(upload_settings.redis_url),
    )
    await worker.main()
    await worker.close()

    async with app_client(upload_settings) as c:
        job = await c.get(f"/v1/jobs/{job_id}", headers=headers)
        assert job.json()["status"] == "ready"


async def test_concurrent_duplicates_reuse_one_document(
    client: httpx.AsyncClient, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    content = uuid4().hex.encode()
    responses = await asyncio.gather(
        *(post_upload(client, token, content=content) for _ in range(5))
    )
    assert [r.status_code for r in responses] == [202] * 5
    assert len({r.json()["document_id"] for r in responses}) == 1
