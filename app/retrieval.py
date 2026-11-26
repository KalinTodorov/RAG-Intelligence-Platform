"""Hybrid retrieval — the ACL predicate lives INSIDE the SQL, fusion outside.

Layer 1 of the spec's access-control stack: both the dense and the keyword leg
filter on the authorized set in their WHERE clause before ranking; post-
filtering alone is never acceptable. The predicate uses the ACL fields copied
onto every chunk, so authorization needs no join — the join to documents only
supplies the citation title.

The optional document_ids filter is ANDed into the same WHERE, so it can only
NARROW the authorized set: restricted or cross-tenant ids contribute nothing.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.acl import acl_predicate
from app.db.models import Chunk, Document
from app.tracing import Tracer

_NULL_TRACER = Tracer()


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: UUID
    document_id: UUID
    title: str
    text: str
    section: str | None
    page_start: int | None
    page_end: int | None


@dataclass(frozen=True)
class Candidate:
    chunk: RetrievedChunk
    score: float


def _authorized_where(
    tenant_id: UUID, principals: Iterable[str], document_ids: Sequence[UUID] | None
) -> list[ColumnElement[bool]]:
    clauses = [acl_predicate(Chunk, tenant_id, principals)]
    if document_ids:
        clauses.append(Chunk.document_id.in_(document_ids))
    return clauses


def _to_chunk(chunk: Chunk, title: str) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=chunk.id,
        document_id=chunk.document_id,
        title=title,
        text=chunk.text,
        section=chunk.section,
        page_start=chunk.page_start,
        page_end=chunk.page_end,
    )


async def dense_search(
    session: AsyncSession,
    tenant_id: UUID,
    principals: Iterable[str],
    query_vector: Sequence[float],
    limit: int,
    document_ids: Sequence[UUID] | None = None,
) -> list[RetrievedChunk]:
    """pgvector cosine nearest neighbors, authorized set only, best first."""
    stmt = (
        select(Chunk, Document.title)
        .join(Document, Document.id == Chunk.document_id)
        .where(
            *_authorized_where(tenant_id, principals, document_ids),
            Chunk.embedding.is_not(None),
        )
        .order_by(Chunk.embedding.cosine_distance(query_vector))
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()
    return [_to_chunk(chunk, title) for chunk, title in rows]


async def keyword_search(
    session: AsyncSession,
    tenant_id: UUID,
    principals: Iterable[str],
    query_text: str,
    limit: int,
    document_ids: Sequence[UUID] | None = None,
) -> list[RetrievedChunk]:
    """tsvector/websearch match ranked by ts_rank, authorized set only."""
    ts_query = func.websearch_to_tsquery("english", query_text)
    stmt = (
        select(Chunk, Document.title)
        .join(Document, Document.id == Chunk.document_id)
        .where(
            *_authorized_where(tenant_id, principals, document_ids),
            # @@ directly: .match() would wrap the tsquery in plainto_tsquery.
            Chunk.content_tsv.op("@@")(ts_query),
        )
        .order_by(func.ts_rank(Chunk.content_tsv, ts_query).desc())
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()
    return [_to_chunk(chunk, title) for chunk, title in rows]


def rrf_fuse(
    dense_ids: Sequence[UUID], keyword_ids: Sequence[UUID], k: int
) -> list[tuple[UUID, float]]:
    """Reciprocal rank fusion: score = sum of 1/(k + rank) over both legs.

    Pure and deterministic; ties break by chunk id so the output never depends
    on leg order.
    """
    scores: dict[UUID, float] = {}
    for leg in (dense_ids, keyword_ids):
        for rank, chunk_id in enumerate(leg, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


async def retrieve_candidates(
    session: AsyncSession,
    tenant_id: UUID,
    principals: Iterable[str],
    query_vector: Sequence[float],
    query_text: str,
    *,
    candidates: int,
    rrf_k: int,
    document_ids: Sequence[UUID] | None = None,
    tracer: Tracer | None = None,
) -> list[Candidate]:
    """Both legs (same ACL predicate) fused into one ranked candidate set.

    The session must carry the RLS tenant setting (tenant_session); the HNSW
    GUC is set transaction-locally so selective ACL filters cannot make the
    index under-return. The optional tracer adds the FR-17 retrieve_dense /
    retrieve_keyword / fuse spans; without one the function is unchanged.
    """
    tracer = tracer if tracer is not None else _NULL_TRACER
    await session.execute(text("SET LOCAL hnsw.iterative_scan = 'strict_order'"))
    with tracer.span("retrieve_dense") as dense_span:
        dense = await dense_search(
            session, tenant_id, principals, query_vector, candidates, document_ids
        )
        dense_span.update(output={"count": len(dense)})
    with tracer.span("retrieve_keyword") as keyword_span:
        keyword = await keyword_search(
            session, tenant_id, principals, query_text, candidates, document_ids
        )
        keyword_span.update(output={"count": len(keyword)})
    chunks = {chunk.chunk_id: chunk for chunk in (*dense, *keyword)}
    with tracer.span("fuse") as fuse_span:
        fused = rrf_fuse([c.chunk_id for c in dense], [c.chunk_id for c in keyword], rrf_k)
        fuse_span.update(output={"candidates": len(fused)})
    return [Candidate(chunk=chunks[chunk_id], score=score) for chunk_id, score in fused]
