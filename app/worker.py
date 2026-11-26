"""ARQ ingestion worker: same image as the API, different entrypoint.

Pipeline (spec ingestion flow): fetch the raw object → parse (pages/headings)
→ structure-first chunking → embed → ONE transaction upserting chunks on the
(document_id, ordinal) key with the document's ACL fields copied onto every
chunk, then the document goes ready. Re-running a job replaces the chunk set
atomically; transient failures retry with exponential backoff.

Each processing attempt runs inside ONE Langfuse trace (FR-18: fetch, parse,
chunk, embed, upsert spans); its trace_id is persisted on the job row and
surfaced by GET /v1/jobs/{id}, and carried by every attempt log line.
"""

import asyncio
from typing import Any
from uuid import UUID, uuid4

import structlog
from arq.connections import RedisSettings
from arq.typing import WorkerSettingsBase
from arq.worker import run_worker
from botocore.exceptions import ClientError
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from app.chunker import Chunk as TextChunk
from app.chunker import chunk_blocks
from app.config import S3_IO_TIMEOUT_S, Settings
from app.db.models import Chunk, Document, IngestionJob
from app.db.session import tenant_session
from app.logging import configure_logging
from app.object_store import s3_client
from app.parsers import ParseError, UnsupportedDocumentError, parse_document
from app.providers import Embedder, EmbedderError, OllamaProvider
from app.tracing import LangfuseTracer, Tracer

logger = structlog.get_logger()


class PermanentIngestError(Exception):
    """Retrying cannot fix this (unreadable bytes, missing object); fail fast."""


async def ping(ctx: dict[str, Any]) -> str:
    """Stub task proving the queue wiring."""
    return "pong"


async def pipeline(ctx: dict[str, Any], document_id: UUID, tenant_id: UUID) -> None:
    settings: Settings = ctx["settings"]
    engine: AsyncEngine = ctx["engine"]
    embedder: Embedder = ctx["embedder"]
    tracer: Tracer = ctx["tracer"]

    async with tenant_session(engine, tenant_id) as session:
        document = (
            await session.execute(select(Document).where(Document.id == document_id))
        ).scalar_one()
    storage_key = document.storage_key
    if storage_key is None:
        raise PermanentIngestError("document has no stored object")

    with tracer.span("fetch") as fetch_span:
        try:
            async with s3_client(settings, timeout_s=S3_IO_TIMEOUT_S) as s3:
                obj = await s3.get_object(Bucket=settings.s3_bucket, Key=storage_key)
                data = await obj["Body"].read()
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "NoSuchKey":
                raise PermanentIngestError("stored object not found") from exc
            raise  # other S3 failures are transient; the retry loop handles them
        fetch_span.update(output={"bytes": len(data)})

    with tracer.span("parse") as parse_span:
        try:
            blocks = parse_document(data, storage_key)
        except (ParseError, UnsupportedDocumentError) as exc:
            raise PermanentIngestError(str(exc)) from exc
        parse_span.update(output={"blocks": len(blocks)})
    with tracer.span("chunk") as chunk_span:
        chunks = chunk_blocks(
            blocks,
            chunk_tokens=settings.chunk_tokens,
            overlap_tokens=settings.chunk_overlap_tokens,
        )
        chunk_span.update(output={"chunks": len(chunks)})
    # Batches run in parallel; the worker-wide semaphore caps concurrent embed
    # calls across ALL jobs so bulk ingestion never overwhelms the model server.
    semaphore: asyncio.Semaphore = ctx["embed_semaphore"]
    batches = [
        chunks[start : start + settings.embed_batch_size]
        for start in range(0, len(chunks), settings.embed_batch_size)
    ]
    results: list[list[list[float]]] = [[] for _ in batches]

    async def embed_batch(index: int, batch: list[TextChunk]) -> None:
        async with semaphore:
            results[index] = await embedder.embed_documents([chunk.text for chunk in batch])

    with tracer.span(
        "embed", metadata={"batches": len(batches), "batch_size": settings.embed_batch_size}
    ) as embed_span:
        async with asyncio.TaskGroup() as tg:
            for index, batch in enumerate(batches):
                tg.create_task(embed_batch(index, batch))
        vectors = [vector for batch_vectors in results for vector in batch_vectors]
        embed_span.update(output={"vectors": len(vectors)})

    with tracer.span("upsert") as upsert_span:
        async with tenant_session(engine, tenant_id) as session:
            # Fresh ACL read under row lock: an ACL change between attempts must
            # be reflected on every chunk, and the upsert serializes against a PATCH.
            document = (
                await session.execute(
                    select(Document).where(Document.id == document_id).with_for_update()
                )
            ).scalar_one()
            if chunks:
                rows = [
                    {
                        "document_id": document_id,
                        "tenant_id": document.tenant_id,
                        "ordinal": chunk.ordinal,
                        "text": chunk.text,
                        "section": chunk.section,
                        "page_start": chunk.page_start,
                        "page_end": chunk.page_end,
                        "token_count": chunk.token_count,
                        "embedding": vector,
                        "visibility": document.visibility,
                        "allowed_principals": document.allowed_principals,
                    }
                    for chunk, vector in zip(chunks, vectors, strict=True)
                ]
                stmt = pg_insert(Chunk).values(rows)
                await session.execute(
                    stmt.on_conflict_do_update(
                        index_elements=[Chunk.document_id, Chunk.ordinal],
                        # Refresh every non-key column from the incoming row.
                        set_={
                            key: getattr(stmt.excluded, key)
                            for key in rows[0]
                            if key not in ("document_id", "ordinal")
                        },
                    )
                )
            # A re-run may produce fewer chunks (e.g. a wider window): drop the
            # previous run's higher ordinals in the same transaction so the stored
            # set is exactly this run's output — never a merge of two runs.
            await session.execute(
                delete(Chunk).where(Chunk.document_id == document_id, Chunk.ordinal >= len(chunks))
            )
            # Ready commits with the chunk set: no window where chunks exist but
            # the document still reads processing.
            await session.execute(
                update(Document)
                .where(Document.id == document_id)
                .values(status="ready", error=None)
            )
        upsert_span.update(output={"chunks": len(chunks)})


async def _set_state(
    engine: AsyncEngine,
    job: IngestionJob,
    status: str,
    error: str | None = None,
    trace_id: str | None = None,
) -> None:
    async with tenant_session(engine, job.tenant_id) as session:
        values: dict[str, Any] = {"status": status, "error": error}
        if trace_id is not None:
            values["trace_id"] = trace_id
        if status == "processing":
            values["attempts"] = IngestionJob.attempts + 1
        await session.execute(update(IngestionJob).where(IngestionJob.id == job.id).values(values))
        await session.execute(
            update(Document)
            .where(Document.id == job.document_id)
            .values(status=status, error=error)
        )


async def _fail_job(engine: AsyncEngine, job: IngestionJob, attempt: int, message: str) -> None:
    # The job row is retained: the failure stays inspectable via the API.
    await _set_state(engine, job, "failed", error=message)
    logger.warning("ingest_job_failed", attempt=attempt, error=message)


def _failure_message(exc: BaseException) -> str:
    """Error text for logs and the job/document error fields — ids and safe
    messages only, never document content (a DB error's str can carry bound
    parameter values, i.e. chunk text)."""
    if isinstance(exc, ExceptionGroup):
        return "; ".join(_failure_message(inner) for inner in exc.exceptions)
    if isinstance(exc, (PermanentIngestError, ParseError, UnsupportedDocumentError, EmbedderError)):
        return str(exc)
    return type(exc).__name__


async def ingest_document(ctx: dict[str, Any], job_id: str) -> None:
    engine: AsyncEngine = ctx["engine"]
    settings: Settings = ctx["settings"]
    tracer: Tracer = ctx["tracer"]
    # ingestion_jobs has no RLS, so the job is readable without a tenant setting.
    async with AsyncSession(engine, expire_on_commit=False) as session, session.begin():
        job = (
            await session.execute(select(IngestionJob).where(IngestionJob.id == UUID(job_id)))
        ).scalar_one_or_none()
    if job is None:
        logger.warning("ingest_job_not_found", job_id=job_id)
        return

    structlog.contextvars.bind_contextvars(
        job_id=job_id, tenant_id=str(job.tenant_id), document_id=str(job.document_id)
    )
    try:
        for attempt in range(1, settings.ingest_max_attempts + 1):
            # One trace per attempt; the job row keeps the latest attempt's id.
            trace_id = uuid4().hex
            structlog.contextvars.bind_contextvars(trace_id=trace_id)
            logger.info("ingest_job_processing", attempt=attempt)
            await _set_state(engine, job, "processing", trace_id=trace_id)
            try:
                with tracer.trace(
                    trace_id=trace_id,
                    name="ingest",
                    metadata={
                        "job_id": job_id,
                        "document_id": str(job.document_id),
                        "tenant_id": str(job.tenant_id),
                        "attempt": attempt,
                    },
                ) as root:
                    await pipeline(ctx, job.document_id, job.tenant_id)
                    # Inside the retry guard: a DB blip marking the job ready must
                    # retry too (the pipeline re-run is idempotent), never strand
                    # the job in processing while the document is already ready.
                    await _set_state(engine, job, "ready")
                    root.update_trace(output={"status": "ready"})
            except PermanentIngestError as exc:
                # Retrying cannot fix unreadable bytes or a missing object.
                await _fail_job(engine, job, attempt, str(exc))
                return
            except Exception as exc:
                message = _failure_message(exc)
                if attempt >= settings.ingest_max_attempts:
                    await _fail_job(engine, job, attempt, message)
                    return
                delay = settings.ingest_retry_base_s * (2 ** (attempt - 1))
                logger.warning(
                    "ingest_attempt_failed", attempt=attempt, retry_in_s=delay, error=message
                )
                await asyncio.sleep(delay)
            else:
                logger.info("ingest_job_ready")
                return
    finally:
        structlog.contextvars.unbind_contextvars("job_id", "tenant_id", "document_id", "trace_id")


async def startup(ctx: dict[str, Any]) -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    ctx["settings"] = settings
    ctx["engine"] = create_async_engine(settings.database_url)
    ctx["embedder"] = OllamaProvider(settings)
    ctx["embed_semaphore"] = asyncio.Semaphore(settings.embed_concurrency)
    ctx["tracer"] = LangfuseTracer(settings) if settings.langfuse_enabled else Tracer()


async def shutdown(ctx: dict[str, Any]) -> None:
    tracer: Tracer = ctx["tracer"]
    await tracer.aclose()
    embedder: Embedder = ctx["embedder"]
    await embedder.aclose()
    engine: AsyncEngine = ctx["engine"]
    await engine.dispose()


class WorkerSettings(WorkerSettingsBase):
    functions = (ping, ingest_document)
    redis_settings = RedisSettings.from_dsn(Settings().redis_url)
    max_jobs = Settings().ingest_concurrency
    # staticmethod: plain function attributes would bind as methods (self).
    on_startup = staticmethod(startup)
    on_shutdown = staticmethod(shutdown)


if __name__ == "__main__":
    run_worker(WorkerSettings)
