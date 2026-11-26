from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import aioboto3
import structlog
from botocore.config import Config as BotoConfig
from botocore.exceptions import ClientError

from app.config import CHECK_TIMEOUT_S, Settings

logger = structlog.get_logger()


@asynccontextmanager
async def s3_client(settings: Settings, timeout_s: float = CHECK_TIMEOUT_S) -> AsyncIterator[Any]:
    """Health checks use the short default; data paths pass a longer timeout
    (a cold object store can take seconds to accept its first write)."""
    session = aioboto3.Session()
    async with session.client(
        "s3",
        endpoint_url=settings.s3_endpoint_url,
        aws_access_key_id=settings.s3_access_key_id,
        aws_secret_access_key=settings.s3_secret_access_key,
        region_name=settings.s3_region,
        config=BotoConfig(
            connect_timeout=timeout_s,
            read_timeout=timeout_s,
            retries={"max_attempts": 1},
        ),
    ) as client:
        yield client


async def ensure_bucket(settings: Settings) -> None:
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
