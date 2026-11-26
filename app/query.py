"""POST /v1/query — the full grounded-answer contract (spec query flow).

Authenticate → principals → tenant-scoped transaction → embed question →
hybrid retrieval (ACL inside the SQL) → RRF → optional rerank slot → top_k →
numbered-chunk prompt → structured generation → citation verification →
response. Empty retrieval or zero surviving citations abstains with a short
explanation — never a guess. Provider transport failures are 503, not
abstentions. trace_id is the request id until Langfuse tracing lands.
"""

from typing import Annotated
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncEngine

from app.auth import get_caller
from app.config import Settings
from app.db.session import tenant_session
from app.generation import (
    Citation,
    build_prompt,
    structured_generation,
    verify_citations,
)
from app.providers import LLM, Embedder, EmbedderError, LLMError, Reranker
from app.retrieval import RetrievedChunk, retrieve_candidates
from app.security import Caller

router = APIRouter(prefix="/v1/query", tags=["query"])

NO_SOURCES = "No authorized documents are available to answer this question."
INVALID_OUTPUT = (
    "The model could not produce a valid structured answer; abstaining rather than guessing."
)
NO_VERIFIED_CITATIONS = "No cited passage could be verified against the authorized documents."

logger = structlog.get_logger()


class QueryRequest(BaseModel):
    question: str = Field(min_length=1)
    top_k: int = Field(default=8, ge=1)
    document_ids: list[UUID] | None = None

    @field_validator("question")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("question must not be blank")
        return stripped


class QueryResponse(BaseModel):
    answer: str
    abstained: bool
    citations: list[Citation]
    trace_id: str


def _abstain(explanation: str, trace_id: str) -> QueryResponse:
    return QueryResponse(answer=explanation, abstained=True, citations=[], trace_id=trace_id)


@router.post("")
async def query(
    request: Request,
    body: QueryRequest,
    caller: Annotated[Caller, Depends(get_caller)],
) -> QueryResponse:
    settings: Settings = request.app.state.settings
    engine: AsyncEngine = request.app.state.engine
    embedder: Embedder = request.app.state.embedder
    llm: LLM = request.app.state.llm
    reranker: Reranker = request.app.state.reranker
    trace_id: str = request.state.request_id

    try:
        vector = await embedder.embed_query(body.question)
        async with tenant_session(engine, caller.tenant_id) as session:
            candidates = await retrieve_candidates(
                session,
                caller.tenant_id,
                caller.principals,
                vector,
                body.question,
                candidates=settings.retrieval_candidates,
                rrf_k=settings.rrf_k,
                document_ids=body.document_ids,
            )
        chunks: list[RetrievedChunk] = [candidate.chunk for candidate in candidates]
        if settings.rerank_enabled:
            chunks = list(await reranker.rerank(body.question, chunks))
        top = chunks[: body.top_k]
        if not top:
            logger.info("query_abstained", reason="no_sources")
            return _abstain(NO_SOURCES, trace_id)
        generated = await structured_generation(llm, build_prompt(body.question, top))
    except (EmbedderError, LLMError) as exc:
        logger.warning("query_model_unavailable", error=type(exc).__name__)
        raise HTTPException(status_code=503, detail="model service unavailable") from exc

    if generated is None:
        logger.info("query_abstained", reason="invalid_output")
        return _abstain(INVALID_OUTPUT, trace_id)
    citations = verify_citations(generated.claims, top)
    if not citations:
        logger.info("query_abstained", reason="no_verified_citations")
        return _abstain(NO_VERIFIED_CITATIONS, trace_id)
    logger.info("query_answered", citation_count=len(citations))
    return QueryResponse(
        answer=generated.answer, abstained=False, citations=citations, trace_id=trace_id
    )
