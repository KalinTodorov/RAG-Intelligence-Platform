"""Narrow document listing proving the identity → tenant → ACL chain.

RLS is tenant-only, so the per-document ACL predicate is applied here too —
without it, members would see restricted titles.
"""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.acl import acl_predicate
from app.auth import get_caller
from app.db.models import Document
from app.db.session import tenant_session
from app.security import Caller

router = APIRouter(prefix="/v1/documents", tags=["documents"])


class DocumentSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    visibility: str
    status: str
    created_at: datetime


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
