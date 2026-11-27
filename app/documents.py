"""Document upload, listing, and live ACL management.

Listing: RLS is tenant-only, so the per-document ACL predicate is applied here
too — without it, members would see restricted titles.

ACL PATCH (admin): document and ALL its chunks update in one transaction, so
the change applies to the very next query with no re-ingestion.

Upload (spec ingestion flow): validation → SHA-256 → per-tenant dedup → object
store → document + job rows → enqueue → 202. No parsing in the request. Dedup
reuses an existing document only for authorized callers and never touches its
ACL; unauthorized duplicates get a generic 409 with no id or title.
"""

import hashlib
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

import structlog
from arq.connections import RedisSettings, create_pool
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict, field_validator, model_validator
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.acl import acl_predicate
from app.auth import get_caller
from app.config import S3_IO_TIMEOUT_S, Settings
from app.db.models import Chunk, Document, IngestionJob
from app.db.session import tenant_session
from app.object_store import s3_client
from app.security import Caller

router = APIRouter(prefix="/v1/documents", tags=["documents"])

logger = structlog.get_logger()

SUPPORTED_EXTENSIONS = frozenset({".pdf", ".html", ".htm", ".docx", ".txt"})


class DocumentSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    content_hash: str
    visibility: str
    status: str
    created_at: datetime


class UploadAccepted(BaseModel):
    document_id: UUID
    job_id: UUID
    status: str


class AclUpdate(BaseModel):
    visibility: Literal["tenant", "restricted"]
    allowed_principals: list[str] = []

    @field_validator("allowed_principals")
    @classmethod
    def _clean_principals(cls, value: list[str]) -> list[str]:
        return [principal.strip() for principal in value if principal.strip()]

    @model_validator(mode="after")
    def _restricted_requires_principals(self) -> "AclUpdate":
        if self.visibility == "restricted" and not self.allowed_principals:
            raise ValueError("allowed_principals is required for restricted visibility")
        return self


class AclUpdated(BaseModel):
    document_id: UUID
    visibility: str
    allowed_principals: list[str]


async def _enqueue_ingest(settings: Settings, job_id: UUID) -> None:
    try:
        async with await create_pool(RedisSettings.from_dsn(settings.redis_url)) as pool:
            # _job_id dedups at the queue: re-enqueuing a job that is already
            # queued (or recently ran) is a no-op instead of a double ingest.
            await pool.enqueue_job("ingest_document", str(job_id), _job_id=str(job_id))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="ingestion queue unavailable") from exc


async def _reuse_existing(
    session: AsyncSession, caller: Caller, existing: Document
) -> tuple[UUID, UUID, str, bool]:
    """Authorized-only dedup reuse; the existing ACL is never touched."""
    authorized = (
        await session.execute(
            select(Document.id).where(
                Document.id == existing.id,
                acl_predicate(Document, caller.tenant_id, caller.principals),
            )
        )
    ).scalar_one_or_none()
    if authorized is None:
        raise HTTPException(status_code=409, detail="a document with this content already exists")
    job = (
        await session.execute(
            select(IngestionJob)
            .where(IngestionJob.document_id == existing.id)
            .order_by(IngestionJob.created_at.desc(), IngestionJob.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    enqueue = False
    if job is None:
        job = IngestionJob(document_id=existing.id, tenant_id=caller.tenant_id)
        session.add(job)
        await session.flush()
        enqueue = True
    elif job.status == "pending":
        # A pending job may never have reached the queue (e.g. an earlier 503);
        # re-uploading is the recovery path. _job_id makes this idempotent.
        enqueue = True
    return existing.id, job.id, job.status, enqueue


@router.post("", status_code=202)
async def upload_document(
    request: Request,
    caller: Annotated[Caller, Depends(get_caller)],
    file: Annotated[UploadFile, File()],
    title: Annotated[str | None, Form()] = None,
    visibility: Annotated[Literal["tenant", "restricted"], Form()] = "tenant",
    allowed_principals: Annotated[str | None, Form()] = None,
) -> UploadAccepted:
    """Multipart upload; allowed_principals is a comma-separated principal list."""
    settings: Settings = request.app.state.settings
    engine: AsyncEngine = request.app.state.engine

    principals = [p.strip() for p in (allowed_principals or "").split(",") if p.strip()]
    if visibility == "restricted" and not principals:
        raise HTTPException(
            status_code=422, detail="allowed_principals is required for restricted visibility"
        )
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=415, detail="unsupported file type; supported: pdf, html, docx, txt"
        )
    limit = settings.max_upload_mb * 1024 * 1024
    content = await file.read(limit + 1)
    if len(content) > limit:
        raise HTTPException(
            status_code=413, detail=f"file exceeds MAX_UPLOAD_MB={settings.max_upload_mb}"
        )
    content_hash = hashlib.sha256(content).hexdigest()

    async with tenant_session(engine, caller.tenant_id) as session:
        existing = (
            await session.execute(
                select(Document).where(
                    Document.tenant_id == caller.tenant_id,
                    Document.content_hash == content_hash,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            document_id, job_id, status, enqueue = await _reuse_existing(session, caller, existing)
        else:
            document_id = uuid4()
            storage_key = f"{caller.tenant_id}/{document_id}{suffix}"
            async with s3_client(settings, timeout_s=S3_IO_TIMEOUT_S) as s3:
                await s3.put_object(Bucket=settings.s3_bucket, Key=storage_key, Body=content)
            document = Document(
                id=document_id,
                tenant_id=caller.tenant_id,
                title=title or file.filename or "untitled",
                content_hash=content_hash,
                visibility=visibility,
                allowed_principals=principals,
                storage_key=storage_key,
            )
            job = IngestionJob(document_id=document_id, tenant_id=caller.tenant_id)
            try:
                async with session.begin_nested():
                    session.add_all([document, job])
                    await session.flush()
            except IntegrityError:
                # A concurrent duplicate won the hash race; reuse its document.
                winner = (
                    await session.execute(
                        select(Document).where(
                            Document.tenant_id == caller.tenant_id,
                            Document.content_hash == content_hash,
                        )
                    )
                ).scalar_one()
                document_id, job_id, status, enqueue = await _reuse_existing(
                    session, caller, winner
                )
            else:
                job_id, status, enqueue = job.id, job.status, True

    if enqueue:
        await _enqueue_ingest(settings, job_id)
    return UploadAccepted(document_id=document_id, job_id=job_id, status=status)


@router.get("")
async def list_documents(
    request: Request, caller: Annotated[Caller, Depends(get_caller)]
) -> list[DocumentSummary]:
    engine: AsyncEngine = request.app.state.engine
    async with tenant_session(engine, caller.tenant_id) as session:
        stmt = (
            select(Document)
            .where(acl_predicate(Document, caller.tenant_id, caller.principals))
            .order_by(Document.created_at, Document.id)
        )
        documents = (await session.execute(stmt)).scalars().all()
    return [DocumentSummary.model_validate(document) for document in documents]


@router.patch("/{document_id}/acl")
async def update_document_acl(
    document_id: UUID,
    body: AclUpdate,
    request: Request,
    caller: Annotated[Caller, Depends(get_caller)],
) -> AclUpdated:
    """Admin-only ACL management, effective on the very next query.

    Scope is the whole firm, not the caller's principals: an admin must be
    able to grant access to restricted documents they cannot themselves read.
    RLS plus the tenant predicate keep the lookup inside the firm; anything
    else is the same generic 404.
    """
    if caller.role != "admin":
        raise HTTPException(status_code=403, detail="admin role required")
    engine: AsyncEngine = request.app.state.engine
    async with tenant_session(engine, caller.tenant_id) as session:
        # Same row lock as the worker's ACL-copying upsert: document and
        # chunks commit together and never disagree, even under a concurrent
        # PATCH or re-ingestion.
        document = (
            await session.execute(
                select(Document)
                .where(Document.id == document_id, Document.tenant_id == caller.tenant_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if document is None:
            raise HTTPException(status_code=404, detail="document not found")
        await session.execute(
            update(Chunk)
            .where(Chunk.document_id == document_id, Chunk.tenant_id == caller.tenant_id)
            .values(visibility=body.visibility, allowed_principals=body.allowed_principals)
        )
        document.visibility = body.visibility
        document.allowed_principals = body.allowed_principals
    # After commit: the event marks a persisted permission change, ids only.
    logger.info(
        "document_acl_updated",
        document_id=str(document_id),
        visibility=body.visibility,
        principal_count=len(body.allowed_principals),
    )
    return AclUpdated(
        document_id=document_id,
        visibility=body.visibility,
        allowed_principals=body.allowed_principals,
    )
