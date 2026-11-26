"""ARQ ingestion worker: same image as the API, different entrypoint.

Ticket 03 ships the stub lifecycle pending → processing → ready; the real
parse/chunk/embed/upsert pipeline lands in tickets 04-05 behind `pipeline`.
"""

from typing import Any
from uuid import UUID

import structlog
from arq.connections import RedisSettings
from arq.typing import WorkerSettingsBase
from arq.worker import run_worker
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from app.config import Settings
from app.db.models import Document, IngestionJob
from app.db.session import tenant_session
from app.logging import configure_logging

logger = structlog.get_logger()


async def ping(ctx: dict[str, Any]) -> str:
    """Stub task proving the queue wiring."""
    return "pong"


async def pipeline(ctx: dict[str, Any], document_id: UUID, tenant_id: UUID) -> None:
    """Stub pipeline: parse/chunk/embed/upsert land in tickets 04-05."""


async def _set_state(
    engine: AsyncEngine, tenant_id: UUID, document_id: UUID, job_id: UUID, status: str
) -> None:
    async with tenant_session(engine, tenant_id) as session:
        values: dict[str, Any] = {"status": status}
        if status == "processing":
            values["attempts"] = IngestionJob.attempts + 1
        await session.execute(update(IngestionJob).where(IngestionJob.id == job_id).values(values))
        await session.execute(
            update(Document).where(Document.id == document_id).values(status=status)
        )


async def ingest_document(ctx: dict[str, Any], job_id: str) -> None:
    engine: AsyncEngine = ctx["engine"]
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
        logger.info("ingest_job_processing")
        await _set_state(engine, job.tenant_id, job.document_id, job.id, "processing")
        await pipeline(ctx, job.document_id, job.tenant_id)
        await _set_state(engine, job.tenant_id, job.document_id, job.id, "ready")
        logger.info("ingest_job_ready")
    finally:
        structlog.contextvars.unbind_contextvars("job_id", "tenant_id", "document_id")


async def startup(ctx: dict[str, Any]) -> None:
    settings = Settings()
    configure_logging(settings.log_level)
    ctx["settings"] = settings
    ctx["engine"] = create_async_engine(settings.database_url)


async def shutdown(ctx: dict[str, Any]) -> None:
    engine: AsyncEngine = ctx["engine"]
    await engine.dispose()


class WorkerSettings(WorkerSettingsBase):
    functions = (ping, ingest_document)
    redis_settings = RedisSettings.from_dsn(Settings().redis_url)
    # staticmethod: plain function attributes would bind as methods (self).
    on_startup = staticmethod(startup)
    on_shutdown = staticmethod(shutdown)


if __name__ == "__main__":
    run_worker(WorkerSettings)
