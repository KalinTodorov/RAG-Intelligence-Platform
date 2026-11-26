"""Ingestion lifecycle.

Seam 2 (direct ARQ callable) observes the intermediate processing state and
re-run behavior, which the API cannot reach; one seam-1 test proves the full
enqueue → worker pickup → ready round trip against real Redis.
"""

from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from arq.connections import RedisSettings
from arq.worker import create_worker
from sqlalchemy.ext.asyncio import create_async_engine

from app import worker as worker_module
from app.config import Settings
from app.main import create_app
from app.worker import WorkerSettings, ingest_document
from tests.conftest import post_upload, token_for


def test_worker_registers_the_ingest_task() -> None:
    assert ingest_document in WorkerSettings.functions


async def test_job_lifecycle_pending_processing_ready(
    upload_settings: Settings, jwt_keypair: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    headers = {"Authorization": f"Bearer {token}"}
    app = create_app(upload_settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await post_upload(client, token)
            assert response.status_code == 202
            job_id = response.json()["job_id"]
            document_id = response.json()["document_id"]
            job = await client.get(f"/v1/jobs/{job_id}", headers=headers)
            assert job.json()["status"] == "pending"

            observed: dict[str, str] = {}

            async def observing_pipeline(
                ctx: dict[str, Any], pipeline_document_id: UUID, tenant_id: UUID
            ) -> None:
                mid_job = await client.get(f"/v1/jobs/{job_id}", headers=headers)
                observed["job"] = mid_job.json()["status"]
                listing = await client.get("/v1/documents", headers=headers)
                observed["document"] = next(
                    d["status"] for d in listing.json() if d["id"] == str(pipeline_document_id)
                )

            monkeypatch.setattr(worker_module, "pipeline", observing_pipeline)
            engine = create_async_engine(upload_settings.database_url)
            try:
                await ingest_document({"engine": engine, "settings": upload_settings}, job_id)
            finally:
                await engine.dispose()

            assert observed == {"job": "processing", "document": "processing"}
            job = await client.get(f"/v1/jobs/{job_id}", headers=headers)
            assert job.json()["status"] == "ready"
            assert job.json()["attempts"] == 1
            assert job.json()["error"] is None
            listing = await client.get("/v1/documents", headers=headers)
            doc = next(d for d in listing.json() if d["id"] == document_id)
            assert doc["status"] == "ready"


async def test_rerun_is_idempotent_and_counts_attempts(
    upload_settings: Settings, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    headers = {"Authorization": f"Bearer {token}"}
    app = create_app(upload_settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await post_upload(client, token)
            job_id = response.json()["job_id"]
            engine = create_async_engine(upload_settings.database_url)
            try:
                ctx: dict[str, Any] = {"engine": engine, "settings": upload_settings}
                await ingest_document(ctx, job_id)
                await ingest_document(ctx, job_id)
            finally:
                await engine.dispose()
            job = await client.get(f"/v1/jobs/{job_id}", headers=headers)
            assert job.json()["status"] == "ready"
            assert job.json()["attempts"] == 2


async def test_missing_job_is_a_noop(upload_settings: Settings) -> None:
    engine = create_async_engine(upload_settings.database_url)
    try:
        await ingest_document({"engine": engine, "settings": upload_settings}, str(uuid4()))
    finally:
        await engine.dispose()


async def test_enqueued_job_reaches_ready_through_real_queue(
    upload_settings: Settings, jwt_keypair: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", upload_settings.database_url)
    monkeypatch.setenv("REDIS_URL", upload_settings.redis_url)
    token = token_for("member-a", jwt_keypair[0])
    headers = {"Authorization": f"Bearer {token}"}

    app = create_app(upload_settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await post_upload(client, token)
            assert response.status_code == 202
            job_id = response.json()["job_id"]

    worker = create_worker(
        WorkerSettings,
        burst=True,
        redis_settings=RedisSettings.from_dsn(upload_settings.redis_url),
    )
    await worker.main()
    await worker.close()

    app = create_app(upload_settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            job = await client.get(f"/v1/jobs/{job_id}", headers=headers)
            assert job.status_code == 200
            assert job.json()["status"] == "ready"
