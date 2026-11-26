import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import uuid4

import structlog
from botocore.exceptions import ClientError
from fastapi import FastAPI, Request
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from app.config import CHECK_TIMEOUT_S, Settings
from app.health import router as health_router
from app.logging import configure_logging
from app.object_store import s3_client

logger = structlog.get_logger()


async def _ensure_bucket(settings: Settings) -> None:
    try:
        async with s3_client(settings) as client:
            try:
                await client.create_bucket(Bucket=settings.s3_bucket)
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code")
                if code not in ("BucketAlreadyExists", "BucketAlreadyOwnedByYou"):
                    raise
    except Exception:
        logger.warning("object_store_unavailable_at_startup", endpoint_url=settings.s3_endpoint_url)


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings if settings is not None else Settings()
    configure_logging(resolved.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.settings = resolved
        app.state.engine = create_async_engine(
            resolved.database_url, connect_args={"timeout": CHECK_TIMEOUT_S}
        )
        await _ensure_bucket(resolved)
        yield
        await app.state.engine.dispose()

    app = FastAPI(title="rag-dd-platform", lifespan=lifespan)
    app.include_router(health_router)

    @app.middleware("http")
    async def request_context(request: Request, call_next: RequestResponseEndpoint) -> Response:
        request_id = uuid4().hex
        structlog.contextvars.bind_contextvars(request_id=request_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
            logger.info(
                "http_request",
                method=request.method,
                path=request.url.path,
                status_code=response.status_code,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
        finally:
            structlog.contextvars.clear_contextvars()
        response.headers["X-Request-ID"] = request_id
        return response

    return app


app = create_app()
