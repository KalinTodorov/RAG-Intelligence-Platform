"""Job status endpoint.

ingestion_jobs has NO RLS (spec), so tenant isolation and document visibility
are enforced explicitly here: an outsider must not learn that a restricted
document's job exists. Every rejection is the same generic 404.
"""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.acl import acl_predicate
from app.auth import get_caller
from app.db.models import Document, IngestionJob
from app.db.session import tenant_session
from app.security import Caller

router = APIRouter(prefix="/v1/jobs", tags=["jobs"])


class JobStatus(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    document_id: UUID
    status: str
    attempts: int
    error: str | None
    trace_id: str | None
    created_at: datetime
    updated_at: datetime


@router.get("/{job_id}")
async def get_job(
    job_id: UUID, request: Request, caller: Annotated[Caller, Depends(get_caller)]
) -> JobStatus:
    engine: AsyncEngine = request.app.state.engine
    async with tenant_session(engine, caller.tenant_id) as session:
        job = (
            await session.execute(
                select(IngestionJob).where(
                    IngestionJob.id == job_id, IngestionJob.tenant_id == caller.tenant_id
                )
            )
        ).scalar_one_or_none()
        if job is not None:
            visible_document = (
                await session.execute(
                    select(Document.id).where(
                        Document.id == job.document_id,
                        acl_predicate(Document, caller.tenant_id, caller.principals),
                    )
                )
            ).scalar_one_or_none()
            if visible_document is not None:
                return JobStatus.model_validate(job)
    raise HTTPException(status_code=404, detail="job not found")
