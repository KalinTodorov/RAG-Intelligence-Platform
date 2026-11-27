import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

import structlog
from fastapi import FastAPI, Request
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from app.config import CHECK_TIMEOUT_S, Settings
from app.documents import router as documents_router
from app.health import router as health_router
from app.jobs import router as jobs_router
from app.logging import configure_logging
from app.object_store import ensure_bucket
from app.providers import (
    LLM,
    Embedder,
    FakeEmbedder,
    FakeLLM,
    OllamaProvider,
    Reranker,
)
from app.query import router as query_router
from app.rerank import select_reranker
from app.tracing import LangfuseTracer, Tracer

logger = structlog.get_logger()


def _tenant_field(request: Request) -> dict[str, str]:
    tenant_id: str | None = getattr(request.state, "tenant_id", None)
    return {"tenant_id": tenant_id} if tenant_id else {}


def create_app(
    settings: Settings | None = None,
    *,
    embedder: Embedder | None = None,
    llm: LLM | None = None,
    reranker: Reranker | None = None,
    tracer: Tracer | None = None,
) -> FastAPI:
    """Provider/tracer overrides are the test seam for scripted fakes; the
    default selection is env-only (PROVIDER_MODE, LANGFUSE_ENABLED), like all
    other configuration."""
    resolved = settings if settings is not None else Settings()
    configure_logging(resolved.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.settings = resolved
        app.state.engine = create_async_engine(
            resolved.database_url, connect_args={"timeout": CHECK_TIMEOUT_S}
        )
        if resolved.provider_mode == "fake":
            app.state.embedder = embedder or FakeEmbedder()
            app.state.llm = llm or FakeLLM()
        else:
            # One HTTP client implements both interfaces (spec, locked);
            # created only when at least one interface is not overridden.
            shared = None if embedder is not None and llm is not None else OllamaProvider(resolved)
            app.state.embedder = embedder if embedder is not None else shared
            app.state.llm = llm if llm is not None else shared
        app.state.reranker = select_reranker(resolved, reranker)
        app.state.tracer = tracer or (
            LangfuseTracer(resolved) if resolved.langfuse_enabled else Tracer()
        )
        await ensure_bucket(resolved)
        yield
        await app.state.tracer.aclose()
        await app.state.embedder.aclose()
        if app.state.llm is not app.state.embedder:
            await app.state.llm.aclose()
        await app.state.reranker.aclose()
        await app.state.engine.dispose()

    app = FastAPI(title="rag-dd-platform", lifespan=lifespan)
    app.include_router(health_router)
    app.include_router(documents_router)
    app.include_router(jobs_router)
    app.include_router(query_router)

    @app.middleware("http")
    async def request_context(request: Request, call_next: RequestResponseEndpoint) -> Response:
        request_id = uuid4().hex
        request.state.request_id = request_id
        # trace_id == request_id: query traces use it verbatim (32-hex, the
        # Langfuse format), and every log line correlates to the same id.
        structlog.contextvars.bind_contextvars(request_id=request_id, trace_id=request_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            logger.exception(
                "http_request",
                method=request.method,
                path=request.url.path,
                status_code=500,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                **_tenant_field(request),
            )
            structlog.contextvars.clear_contextvars()
            raise
        logger.info(
            "http_request",
            method=request.method,
            path=request.url.path,
            status_code=response.status_code,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
            **_tenant_field(request),
        )
        structlog.contextvars.clear_contextvars()
        response.headers["X-Request-ID"] = request_id
        return response

    return app


app = create_app()
