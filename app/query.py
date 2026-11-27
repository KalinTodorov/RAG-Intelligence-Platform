"""POST /v1/query — the full grounded-answer contract (spec query flow).

Authenticate → principals → tenant-scoped transaction → embed question →
hybrid retrieval (ACL inside the SQL) → RRF → optional rerank slot → top_k →
numbered-chunk prompt → structured generation → citation verification →
response. Empty retrieval or zero surviving citations abstains with a short
explanation — never a guess. Provider transport failures are 503, not
abstentions.

The whole flow runs inside ONE Langfuse trace whose id is the request_id
(FR-17): auth, embed_query, retrieve_dense, retrieve_keyword, fuse, rerank
(when enabled), generate, verify. Auth runs inside the handler — same
get_caller path as every other endpoint — so it gets a span too.
"""

from uuid import UUID

import structlog
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncEngine

from app.auth import bearer_scheme, get_caller
from app.config import Settings
from app.db.session import tenant_session
from app.generation import (
    Citation,
    build_prompt,
    structured_generation,
    verify_citations,
)
from app.providers import LLM, Embedder, EmbedderError, LLMError, Reranker, RerankerError
from app.retrieval import RetrievedChunk, retrieve_candidates
from app.tracing import Span, Tracer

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


def _abstain(
    root: Span,
    explanation: str,
    reason: str,
    trace_id: str,
    retrieved_document_ids: list[str],
    retrieved_chunk_ids: list[str],
) -> QueryResponse:
    logger.info("query_abstained", reason=reason)
    root.update_trace(
        output={
            "abstained": True,
            "reason": reason,
            "retrieved_document_ids": retrieved_document_ids,
            "retrieved_chunk_ids": retrieved_chunk_ids,
        }
    )
    return QueryResponse(answer=explanation, abstained=True, citations=[], trace_id=trace_id)


@router.post("")
async def query(request: Request, body: QueryRequest) -> QueryResponse:
    settings: Settings = request.app.state.settings
    engine: AsyncEngine = request.app.state.engine
    embedder: Embedder = request.app.state.embedder
    llm: LLM = request.app.state.llm
    reranker: Reranker = request.app.state.reranker
    tracer: Tracer = request.app.state.tracer
    trace_id: str = request.state.request_id

    with tracer.trace(
        trace_id=trace_id,
        name="query",
        input={
            "question": body.question,
            "top_k": body.top_k,
            "document_ids": (
                [str(doc_id) for doc_id in body.document_ids] if body.document_ids else None
            ),
        },
    ) as root:
        with tracer.span("auth") as auth_span:
            caller = await get_caller(request, await bearer_scheme(request))
            auth_span.update(
                output={"role": caller.role, "principal_count": len(caller.principals)}
            )
        root.update_trace(
            user_id=caller.sub,
            tags=[f"tenant:{caller.tenant_id}"],
            metadata={"tenant_id": str(caller.tenant_id)},
        )
        try:
            with tracer.span("embed_query") as embed_span:
                vector = await embedder.embed_query(body.question)
                embed_span.update(output={"dim": len(vector), "model": settings.embed_model})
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
                    tracer=tracer,
                )
            chunks: list[RetrievedChunk] = [candidate.chunk for candidate in candidates]
            if settings.rerank_enabled:
                with tracer.span("rerank") as rerank_span:
                    chunks = list(await reranker.rerank(body.question, chunks))
                    # Count only (AC-9): never chunk text or scores.
                    rerank_span.update(output={"candidates": len(chunks)})
            top = chunks[: body.top_k]
            # Ids only (AC-9): the eval runner reads the top-k retrieved set
            # from the trace for retrieval_hit_rate@k and the leak gate, and
            # the chunk ids for the faithfulness judge's context join.
            retrieved_document_ids = list(dict.fromkeys(str(c.document_id) for c in top))
            retrieved_chunk_ids = [str(c.chunk_id) for c in top]
            if not top:
                return _abstain(root, NO_SOURCES, "no_sources", trace_id, [], [])
            with tracer.span("generate", metadata={"model": settings.llm_model}) as generate_span:
                generated = await structured_generation(llm, build_prompt(body.question, top))
                generate_span.update(output={"valid_output": generated is not None})
        except (EmbedderError, LLMError, RerankerError) as exc:
            logger.warning("query_model_unavailable", error=type(exc).__name__)
            root.update_trace(output={"error": "model_unavailable"})
            raise HTTPException(status_code=503, detail="model service unavailable") from exc

        if generated is None:
            return _abstain(
                root,
                INVALID_OUTPUT,
                "invalid_output",
                trace_id,
                retrieved_document_ids,
                retrieved_chunk_ids,
            )
        with tracer.span("verify") as verify_span:
            citations = verify_citations(generated.claims, top)
            verify_span.update(
                output={"claims": len(generated.claims), "citations": len(citations)}
            )
        if not citations:
            return _abstain(
                root,
                NO_VERIFIED_CITATIONS,
                "no_verified_citations",
                trace_id,
                retrieved_document_ids,
                retrieved_chunk_ids,
            )
        logger.info("query_answered", citation_count=len(citations))
        root.update_trace(
            output={
                "abstained": False,
                "answer": generated.answer,
                "citation_count": len(citations),
                "chunk_ids": [str(citation.chunk_id) for citation in citations],
                "retrieved_document_ids": retrieved_document_ids,
                "retrieved_chunk_ids": retrieved_chunk_ids,
            }
        )
        return QueryResponse(
            answer=generated.answer, abstained=False, citations=citations, trace_id=trace_id
        )
