import asyncio

import redis.asyncio as aioredis
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config import CHECK_TIMEOUT_S, Settings
from app.object_store import s3_client

router = APIRouter()


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


async def check_database(engine: AsyncEngine) -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def check_redis(url: str) -> bool:
    client = aioredis.from_url(  # type: ignore[no-untyped-call]
        url, socket_connect_timeout=CHECK_TIMEOUT_S, socket_timeout=CHECK_TIMEOUT_S
    )
    try:
        await client.ping()
        return True
    except Exception:
        return False
    finally:
        await client.aclose()


async def check_object_store(settings: Settings) -> bool:
    try:
        async with s3_client(settings) as client:
            await client.head_bucket(Bucket=settings.s3_bucket)
        return True
    except Exception:
        return False


@router.get("/readyz")
async def readyz(request: Request) -> JSONResponse:
    settings: Settings = request.app.state.settings
    engine: AsyncEngine = request.app.state.engine
    db_ok, redis_ok, s3_ok = await asyncio.gather(
        check_database(engine),
        check_redis(settings.redis_url),
        check_object_store(settings),
    )
    checks = {"database": db_ok, "redis": redis_ok, "object_store": s3_ok}
    healthy = all(checks.values())
    body = {
        "status": "ok" if healthy else "unhealthy",
        "checks": {name: "ok" if ok else "unavailable" for name, ok in checks.items()},
    }
    return JSONResponse(body, status_code=200 if healthy else 503)
