"""Ingestion lifecycle.

Seam 2 (direct ARQ callable) observes the intermediate processing state and
re-run behavior, which the API cannot reach; one seam-1 test proves the full
enqueue → worker pickup → ready round trip against real Redis.
"""

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from arq.connections import RedisSettings
from arq.worker import create_worker
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app import worker as worker_module
from app.chunker import chunk_blocks
from app.config import Settings
from app.db.models import EMBEDDING_DIM, Chunk, Document
from app.db.session import tenant_session
from app.object_store import s3_client
from app.parsers import parse_document
from app.personas import DEMO_RESTRICTED_PRINCIPALS, TENANT_A_ID
from app.providers import Embedder, EmbedderError, FakeEmbedder
from app.worker import WorkerSettings, ingest_document
from tests.conftest import app_client, post_upload, token_for

FILINGS_DIR = Path(__file__).parent / "fixtures" / "filings"


def unique_filing_bytes() -> bytes:
    """Unique bytes per test: the session DB dedups identical content per tenant,
    and tests upload under different personas/ACLs. A trailing HTML comment is
    ignored by the parser, so the chunk set is the real filing's."""
    filing = (FILINGS_DIR / "aapl-20240928.htm").read_bytes()
    return filing + b"\n<!-- " + uuid4().hex.encode() + b" -->"


def worker_ctx(
    engine: AsyncEngine, settings: Settings, embedder: Embedder | None = None
) -> dict[str, Any]:
    return {
        "engine": engine,
        "settings": settings,
        "embedder": embedder or FakeEmbedder(),
        "embed_semaphore": asyncio.Semaphore(settings.embed_concurrency),
    }


class TrackingEmbedder:
    """Fake vectors plus observability: batch sizes and concurrent-call peak."""

    def __init__(self, delay_s: float = 0.0) -> None:
        self.batch_sizes: list[int] = []
        self.current = 0
        self.peak = 0
        self._delay_s = delay_s
        self._fake = FakeEmbedder()

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.batch_sizes.append(len(texts))
        self.current += 1
        self.peak = max(self.peak, self.current)
        try:
            if self._delay_s:
                await asyncio.sleep(self._delay_s)
            return await self._fake.embed_documents(texts)
        finally:
            self.current -= 1

    async def embed_query(self, text: str) -> list[float]:
        return await self._fake.embed_query(text)

    async def aclose(self) -> None:
        pass


class FlakyEmbedder:
    """Fails the first `failures` calls, then embeds deterministically."""

    def __init__(self, failures: int) -> None:
        self.calls = 0
        self._failures = failures
        self._fake = FakeEmbedder()

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls += 1
        if self.calls <= self._failures:
            raise EmbedderError("embedding request failed")
        return await self._fake.embed_documents(texts)

    async def embed_query(self, text: str) -> list[float]:
        return await self._fake.embed_query(text)

    async def aclose(self) -> None:
        pass


async def test_transient_failure_retries_with_exponential_backoff(
    upload_settings: Settings, jwt_keypair: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    headers = {"Authorization": f"Bearer {token}"}
    settings = upload_settings.model_copy(
        update={"ingest_max_attempts": 3, "ingest_retry_base_s": 0.5}
    )
    delays: list[float] = []

    async def recording_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", recording_sleep)
    async with app_client(settings) as client:
        response = await post_upload(client, token)
        job_id = response.json()["job_id"]
        embedder = FlakyEmbedder(failures=2)
        engine = create_async_engine(settings.database_url)
        try:
            await ingest_document(worker_ctx(engine, settings, embedder), job_id)
        finally:
            await engine.dispose()
        job = await client.get(f"/v1/jobs/{job_id}", headers=headers)
        assert job.json()["status"] == "ready"
        assert job.json()["attempts"] == 3
        assert job.json()["error"] is None

    assert embedder.calls == 3
    assert delays == [0.5, 1.0]


async def test_permanent_parse_failure_fails_fast_and_retains_job(
    upload_settings: Settings, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    headers = {"Authorization": f"Bearer {token}"}
    async with app_client(upload_settings) as client:
        response = await post_upload(
            client, token, content=b"these bytes are not a pdf", filename="broken.pdf"
        )
        assert response.status_code == 202
        job_id = response.json()["job_id"]
        document_id = response.json()["document_id"]
        embedder = TrackingEmbedder()
        engine = create_async_engine(upload_settings.database_url)
        try:
            await ingest_document(worker_ctx(engine, upload_settings, embedder), job_id)
        finally:
            await engine.dispose()

        job = await client.get(f"/v1/jobs/{job_id}", headers=headers)
        assert job.status_code == 200  # the job is retained, not deleted
        assert job.json()["status"] == "failed"
        assert job.json()["attempts"] == 1  # permanent: no retry budget burned
        assert job.json()["error"]
        listing = await client.get("/v1/documents", headers=headers)
        doc = next(d for d in listing.json() if d["id"] == document_id)
        assert doc["status"] == "failed"

    assert embedder.batch_sizes == []  # never reached embedding
    read_engine = create_async_engine(upload_settings.database_url)
    try:
        async with tenant_session(read_engine, TENANT_A_ID) as session:
            count = (
                await session.execute(
                    select(Chunk.id).where(Chunk.document_id == UUID(document_id))
                )
            ).all()
    finally:
        await read_engine.dispose()
    assert count == []


async def test_missing_object_is_permanent_failure(
    upload_settings: Settings, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    headers = {"Authorization": f"Bearer {token}"}
    async with app_client(upload_settings) as client:
        response = await post_upload(client, token)
        job_id = response.json()["job_id"]
        document_id = response.json()["document_id"]

    read_engine = create_async_engine(upload_settings.database_url)
    try:
        async with tenant_session(read_engine, TENANT_A_ID) as session:
            storage_key = (
                await session.execute(
                    select(Document.storage_key).where(Document.id == UUID(document_id))
                )
            ).scalar_one()
    finally:
        await read_engine.dispose()
    async with s3_client(upload_settings, timeout_s=30.0) as s3:
        await s3.delete_object(Bucket=upload_settings.s3_bucket, Key=storage_key)

    engine = create_async_engine(upload_settings.database_url)
    try:
        await ingest_document(worker_ctx(engine, upload_settings), job_id)
    finally:
        await engine.dispose()
    async with app_client(upload_settings) as client:
        job = await client.get(f"/v1/jobs/{job_id}", headers=headers)
        assert job.json()["status"] == "failed"
        assert job.json()["attempts"] == 1
        assert job.json()["error"]


async def test_transient_exhaustion_marks_failed_and_retains_job(
    upload_settings: Settings, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    headers = {"Authorization": f"Bearer {token}"}
    settings = upload_settings.model_copy(
        update={"ingest_max_attempts": 2, "ingest_retry_base_s": 0.0}
    )
    async with app_client(settings) as client:
        response = await post_upload(client, token)
        job_id = response.json()["job_id"]
        document_id = response.json()["document_id"]
        embedder = FlakyEmbedder(failures=99)
        engine = create_async_engine(settings.database_url)
        try:
            await ingest_document(worker_ctx(engine, settings, embedder), job_id)
        finally:
            await engine.dispose()
        job = await client.get(f"/v1/jobs/{job_id}", headers=headers)
        assert job.status_code == 200  # retained for inspection
        assert job.json()["status"] == "failed"
        assert job.json()["attempts"] == 2
        assert job.json()["error"] == "embedding request failed"
        listing = await client.get("/v1/documents", headers=headers)
        doc = next(d for d in listing.json() if d["id"] == document_id)
        assert doc["status"] == "failed"
    assert embedder.calls == 2


async def test_concurrent_jobs_ingest_in_parallel(
    upload_settings: Settings, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    headers = {"Authorization": f"Bearer {token}"}
    async with app_client(upload_settings) as client:
        first = await post_upload(client, token)
        second = await post_upload(client, token)
        # Long enough that job 2 reaches embedding while job 1 is still in it.
        embedder = TrackingEmbedder(delay_s=0.2)
        engine = create_async_engine(upload_settings.database_url)
        try:
            ctx = worker_ctx(engine, upload_settings, embedder)
            await asyncio.gather(
                ingest_document(ctx, first.json()["job_id"]),
                ingest_document(ctx, second.json()["job_id"]),
            )
        finally:
            await engine.dispose()
        for response in (first, second):
            job = await client.get(f"/v1/jobs/{response.json()['job_id']}", headers=headers)
            assert job.json()["status"] == "ready"
    assert embedder.peak >= 2  # the two jobs' embed calls overlapped


async def test_arq_worker_runs_jobs_concurrently(
    upload_settings: Settings, jwt_keypair: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through the real queue: several queued jobs ingest at the same time
    (WorkerSettings.max_jobs = INGEST_CONCURRENCY), not one after another."""
    monkeypatch.setenv("DATABASE_URL", upload_settings.database_url)
    monkeypatch.setenv("REDIS_URL", upload_settings.redis_url)
    monkeypatch.setenv("S3_ENDPOINT_URL", upload_settings.s3_endpoint_url)
    embedder = TrackingEmbedder(delay_s=0.2)
    monkeypatch.setattr(worker_module, "OllamaEmbedder", lambda settings: embedder)
    token = token_for("member-a", jwt_keypair[0])
    headers = {"Authorization": f"Bearer {token}"}
    async with app_client(upload_settings) as client:
        responses = [await post_upload(client, token) for _ in range(3)]

    worker = create_worker(
        WorkerSettings,
        burst=True,
        redis_settings=RedisSettings.from_dsn(upload_settings.redis_url),
    )
    await worker.main()
    await worker.close()

    async with app_client(upload_settings) as client:
        for response in responses:
            job = await client.get(f"/v1/jobs/{response.json()['job_id']}", headers=headers)
            assert job.json()["status"] == "ready"
    assert embedder.peak >= 2


async def test_job_lifecycle_pending_processing_ready(
    upload_settings: Settings, jwt_keypair: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    headers = {"Authorization": f"Bearer {token}"}
    async with app_client(upload_settings) as client:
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
            await ingest_document(worker_ctx(engine, upload_settings), job_id)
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
    async with app_client(upload_settings) as client:
        response = await post_upload(client, token)
        job_id = response.json()["job_id"]
        engine = create_async_engine(upload_settings.database_url)
        try:
            ctx = worker_ctx(engine, upload_settings)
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
        await ingest_document(worker_ctx(engine, upload_settings), str(uuid4()))
    finally:
        await engine.dispose()


async def test_real_filing_reaches_ready_with_embedded_acl_chunks(
    upload_settings: Settings, jwt_keypair: tuple[str, str]
) -> None:
    """Acceptance: a real EDGAR filing becomes authorized, embedded chunks."""
    token = token_for("insider", jwt_keypair[0])
    headers = {"Authorization": f"Bearer {token}"}
    filing = unique_filing_bytes()
    async with app_client(upload_settings) as client:
        response = await post_upload(
            client,
            token,
            content=filing,
            filename="aapl-20240928.htm",
            visibility="restricted",
            allowed_principals=",".join(DEMO_RESTRICTED_PRINCIPALS),
        )
        assert response.status_code == 202
        document_id = response.json()["document_id"]
        job_id = response.json()["job_id"]

        engine = create_async_engine(upload_settings.database_url)
        try:
            await ingest_document(worker_ctx(engine, upload_settings), job_id)
        finally:
            await engine.dispose()

        job = await client.get(f"/v1/jobs/{job_id}", headers=headers)
        assert job.json()["status"] == "ready"
        listing = await client.get("/v1/documents", headers=headers)
        doc = next(d for d in listing.json() if d["id"] == document_id)
        assert doc["status"] == "ready"

    expected = chunk_blocks(parse_document(filing, "aapl-20240928.htm"))
    assert len(expected) > 1  # a real filing, not a toy document
    # Read as the app role under the tenant setting: the assertions double as
    # proof that RLS admits the worker's writes for the owning tenant.
    read_engine = create_async_engine(upload_settings.database_url)
    try:
        async with tenant_session(read_engine, TENANT_A_ID) as session:
            rows = (
                (
                    await session.execute(
                        select(Chunk)
                        .where(Chunk.document_id == UUID(document_id))
                        .order_by(Chunk.ordinal)
                    )
                )
                .scalars()
                .all()
            )
    finally:
        await read_engine.dispose()

    assert len(rows) == len(expected)
    fake = FakeEmbedder()
    for row, chunk in zip(rows, expected, strict=True):
        assert row.ordinal == chunk.ordinal
        assert row.text == chunk.text
        assert row.section == chunk.section
        assert row.page_start == chunk.page_start
        assert row.page_end == chunk.page_end
        assert row.token_count == chunk.token_count
        assert row.tenant_id == TENANT_A_ID
        assert row.visibility == "restricted"
        assert row.allowed_principals == DEMO_RESTRICTED_PRINCIPALS
        assert row.embedding is not None
        assert len(row.embedding) == EMBEDDING_DIM
    # pgvector stores float4: compare with float32 tolerance.
    expected_vector = (await fake.embed_documents([expected[0].text]))[0]
    assert rows[0].embedding == pytest.approx(expected_vector, rel=1e-6, abs=1e-8)


async def test_rerun_replaces_chunk_set_with_no_stale_ordinals(
    upload_settings: Settings, jwt_keypair: tuple[str, str]
) -> None:
    """A re-run with a different window must replace the set, not merge it."""
    token = token_for("member-a", jwt_keypair[0])
    content = (Path(__file__).parent / "fixtures" / "parsers" / "sample.txt").read_bytes()
    async with app_client(upload_settings) as client:
        response = await post_upload(client, token, content=content, filename="sample.txt")
        document_id = response.json()["document_id"]
        job_id = response.json()["job_id"]
        engine = create_async_engine(upload_settings.database_url)
        try:

            async def run_and_read(chunk_tokens: int, overlap: int) -> list[tuple[int, str]]:
                settings = upload_settings.model_copy(
                    update={"chunk_tokens": chunk_tokens, "chunk_overlap_tokens": overlap}
                )
                await ingest_document(worker_ctx(engine, settings), job_id)
                async with tenant_session(engine, TENANT_A_ID) as session:
                    rows = (
                        await session.execute(
                            select(Chunk.ordinal, Chunk.text)
                            .where(Chunk.document_id == UUID(document_id))
                            .order_by(Chunk.ordinal)
                        )
                    ).all()
                return [(ordinal, text) for ordinal, text in rows]

            wide = await run_and_read(600, 80)
            narrow = await run_and_read(50, 10)
            assert len(narrow) > len(wide)
            back = await run_and_read(600, 80)
        finally:
            await engine.dispose()

    assert [ordinal for ordinal, _ in back] == list(range(len(wide)))
    expected = chunk_blocks(parse_document(content, "sample.txt"))
    assert back == [(chunk.ordinal, chunk.text) for chunk in expected]


async def test_embedding_is_batched_by_embed_batch_size(
    upload_settings: Settings, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    filing = unique_filing_bytes()
    settings = upload_settings.model_copy(update={"embed_batch_size": 16})
    async with app_client(settings) as client:
        response = await post_upload(client, token, content=filing, filename="aapl-20240928.htm")
        job_id = response.json()["job_id"]
        embedder = TrackingEmbedder()
        engine = create_async_engine(settings.database_url)
        try:
            await ingest_document(worker_ctx(engine, settings, embedder), job_id)
        finally:
            await engine.dispose()

    total = len(chunk_blocks(parse_document(filing, "aapl-20240928.htm")))
    full, remainder = divmod(total, 16)
    assert embedder.batch_sizes == [16] * full + ([remainder] if remainder else [])


async def test_embed_calls_bounded_by_semaphore(
    upload_settings: Settings, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("member-a", jwt_keypair[0])
    filing = unique_filing_bytes()
    settings = upload_settings.model_copy(update={"embed_batch_size": 8, "embed_concurrency": 2})
    async with app_client(settings) as client:
        response = await post_upload(client, token, content=filing, filename="aapl-20240928.htm")
        job_id = response.json()["job_id"]
        embedder = TrackingEmbedder(delay_s=0.05)
        engine = create_async_engine(settings.database_url)
        try:
            await ingest_document(worker_ctx(engine, settings, embedder), job_id)
        finally:
            await engine.dispose()

    # Ten batches: batches run in parallel, but never more than the semaphore.
    assert embedder.peak == 2


async def test_enqueued_job_reaches_ready_through_real_queue(
    upload_settings: Settings, jwt_keypair: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", upload_settings.database_url)
    monkeypatch.setenv("REDIS_URL", upload_settings.redis_url)
    monkeypatch.setenv("S3_ENDPOINT_URL", upload_settings.s3_endpoint_url)
    monkeypatch.setattr(worker_module, "OllamaEmbedder", lambda settings: FakeEmbedder())
    token = token_for("member-a", jwt_keypair[0])
    headers = {"Authorization": f"Bearer {token}"}

    async with app_client(upload_settings) as client:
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

    async with app_client(upload_settings) as client:
        job = await client.get(f"/v1/jobs/{job_id}", headers=headers)
        assert job.status_code == 200
        assert job.json()["status"] == "ready"
