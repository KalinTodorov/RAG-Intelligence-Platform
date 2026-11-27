"""Shared integration fixtures: one Postgres per session, image pins from compose.

Tests exercise exactly the stack a reviewer runs — docker-compose.yml is the
single source of truth for image versions.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import jwt
import pytest
import yaml
from alembic.config import Config
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from testcontainers.core.container import DockerContainer
from testcontainers.postgres import PostgresContainer
from testcontainers.redis import RedisContainer

from alembic import command
from app.config import Settings
from app.db.bootstrap import APP_DB_ROLE, ensure_app_role
from app.db.models import Tenant
from app.evalkit import EvalItem
from app.evalrun import ItemScore, RunReport
from app.main import create_app
from app.personas import PERSONAS, TENANT_A_ID, TENANT_A_NAME, TENANT_B_ID, TENANT_B_NAME
from app.providers import LLM, Embedder, FakeEmbedder, LLMError, Reranker
from app.tracing import Span, Tracer

PROJECT_ROOT = Path(__file__).resolve().parents[1]
APP_DB_PASSWORD = "rag_app"


def generate_keypair() -> tuple[str, str]:
    """(private_pem, public_pem) — tests mint tokens; the app only ever verifies."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_pem = (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    return private_pem, public_pem


@pytest.fixture(scope="session")
def jwt_keypair() -> tuple[str, str]:
    return generate_keypair()


@pytest.fixture(scope="session")
def make_keypair() -> Callable[[], tuple[str, str]]:
    """Factory for extra keypairs (e.g. wrong-signature attack tokens)."""
    return generate_keypair


@pytest.fixture(scope="session")
def compose_images() -> dict[str, str]:
    compose = yaml.safe_load((PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    return {
        name: service["image"]
        for name, service in compose["services"].items()
        if "image" in service
    }


@pytest.fixture(scope="session")
def pg_owner_url(compose_images: dict[str, str]) -> Iterator[str]:
    """Owner/superuser URL — the role migrations run as, never the app's role."""
    with PostgresContainer(compose_images["postgres"]) as pg:
        _, _, rest = pg.get_connection_url().partition("://")
        yield f"postgresql+asyncpg://{rest}"


@pytest.fixture(scope="session")
def db_settings(pg_owner_url: str) -> Iterator[Settings]:
    """Migrated database; the app connects as the non-owner role, like production."""

    async def _bootstrap() -> None:
        engine = create_async_engine(pg_owner_url)
        try:
            await ensure_app_role(engine, APP_DB_PASSWORD)
        finally:
            await engine.dispose()
        cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
        cfg.set_main_option("sqlalchemy.url", pg_owner_url)
        await asyncio.to_thread(command.upgrade, cfg, "head")

    asyncio.run(_bootstrap())
    _, _, rest = pg_owner_url.partition("://")
    credentials, _, dbname = rest.rpartition("/")
    _, _, host_port = credentials.partition("@")
    yield Settings(
        database_url=f"postgresql+asyncpg://{APP_DB_ROLE}:{APP_DB_PASSWORD}@{host_port}/{dbname}",
        migration_database_url=pg_owner_url,
    )


def _wait_for_s3(endpoint_url: str, timeout_s: float = 120.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            httpx.get(endpoint_url + "/", timeout=2.0)
            return
        except httpx.TransportError:
            time.sleep(0.5)
    raise TimeoutError(f"S3 store at {endpoint_url} did not become ready")


@pytest.fixture(scope="session")
def stack_settings(db_settings: Settings, compose_images: dict[str, str]) -> Iterator[Settings]:
    """Full dependency stack: migrated Postgres plus real Redis and S3 store."""
    with (
        RedisContainer(compose_images["redis"]) as redis,
        DockerContainer(compose_images["seaweedfs"])
        .with_command("server -s3 -dir=/data")
        .with_exposed_ports(8333) as s3,
    ):
        s3_endpoint = f"http://{s3.get_container_host_ip()}:{s3.get_exposed_port(8333)}"
        _wait_for_s3(s3_endpoint)
        yield db_settings.model_copy(
            update={
                "redis_url": (
                    f"redis://{redis.get_container_host_ip()}:{redis.get_exposed_port(6379)}/0"
                ),
                "s3_endpoint_url": s3_endpoint,
            }
        )


def token_for(persona_key: str, private_pem: str, **overrides: object) -> str:
    persona = PERSONAS[persona_key]
    claims: dict[str, object] = {
        "sub": persona.sub,
        "tenant_id": str(persona.tenant_id),
        "groups": list(persona.groups),
        "role": persona.role,
        "exp": datetime.now(UTC) + timedelta(hours=1),
    }
    claims.update(overrides)
    return jwt.encode(claims, private_pem, algorithm="RS256")


async def post_upload(
    client: httpx.AsyncClient,
    token: str,
    *,
    content: bytes | None = None,
    filename: str = "memo.txt",
    **fields: str,
) -> httpx.Response:
    return await client.post(
        "/v1/documents",
        headers={"Authorization": f"Bearer {token}"},
        files={"file": (filename, content if content is not None else uuid4().hex.encode())},
        data=fields,
    )


@pytest.fixture(scope="session")
def tenants(db_settings: Settings) -> Iterator[None]:
    """The two demo tenants (fixed persona UUIDs), seeded idempotently."""

    async def _seed() -> None:
        engine = create_async_engine(db_settings.migration_database_url)
        try:
            async with AsyncSession(engine) as session, session.begin():
                for tenant_id, name in (
                    (TENANT_A_ID, TENANT_A_NAME),
                    (TENANT_B_ID, TENANT_B_NAME),
                ):
                    await session.execute(
                        pg_insert(Tenant)
                        .values(id=tenant_id, name=name)
                        .on_conflict_do_nothing(index_elements=[Tenant.id])
                    )
        finally:
            await engine.dispose()

    asyncio.run(_seed())
    yield


@pytest.fixture
def upload_settings(
    stack_settings: Settings, jwt_keypair: tuple[str, str], tenants: None
) -> Settings:
    return stack_settings.model_copy(update={"jwt_public_key": jwt_keypair[1]})


@asynccontextmanager
async def app_client(
    settings: Settings,
    *,
    embedder: Embedder | None = None,
    llm: LLM | None = None,
    reranker: Reranker | None = None,
    tracer: Tracer | None = None,
) -> AsyncIterator[httpx.AsyncClient]:
    """The seam-1 bootstrap: real app lifespan + httpx ASGI transport.
    Provider overrides inject scripted fakes for behavior the deterministic
    providers cannot produce (invalid output, transport failures); the tracer
    override does the same for Langfuse (RecordingTracer)."""
    app = create_app(settings, embedder=embedder, llm=llm, reranker=reranker, tracer=tracer)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


@pytest.fixture
async def client(upload_settings: Settings, tenants: None) -> AsyncIterator[httpx.AsyncClient]:
    async with app_client(upload_settings) as c:
        yield c


@pytest.fixture
async def app_role_engine(db_settings: Settings) -> AsyncIterator[AsyncEngine]:
    """Engine bound to the NON-OWNER app role — RLS applies to every query."""
    engine = create_async_engine(db_settings.database_url)
    yield engine
    await engine.dispose()


def worker_ctx(
    engine: AsyncEngine,
    settings: Settings,
    embedder: Embedder | None = None,
    tracer: Tracer | None = None,
) -> dict[str, Any]:
    """The seam-2 context: the ARQ callable invoked directly with fakes."""
    return {
        "engine": engine,
        "settings": settings,
        "embedder": embedder or FakeEmbedder(),
        "embed_semaphore": asyncio.Semaphore(settings.embed_concurrency),
        "tracer": tracer or Tracer(),
    }


class _RecordingSpan(Span):
    def __init__(self, updates: list[dict[str, Any]]) -> None:
        self._updates = updates

    def update(self, *, output: Any = None, metadata: Any = None) -> None:
        self._updates.append({"update": {"output": output, "metadata": metadata}})

    def update_trace(
        self,
        *,
        user_id: str | None = None,
        tags: list[str] | None = None,
        metadata: Any = None,
        output: Any = None,
    ) -> None:
        self._updates.append(
            {
                "update_trace": {
                    "user_id": user_id,
                    "tags": tags,
                    "metadata": metadata,
                    "output": output,
                }
            }
        )


class RecordingTracer(Tracer):
    """In-memory tracer: records traces and spans (with nesting) instead of
    exporting — the tracing seam's counterpart to the scripted provider fakes."""

    def __init__(self) -> None:
        self.traces: list[dict[str, Any]] = []
        self.spans: list[dict[str, Any]] = []
        self._trace_id: ContextVar[str | None] = ContextVar("recording_trace_id", default=None)
        self._parent: ContextVar[str | None] = ContextVar("recording_parent", default=None)

    @contextmanager
    def trace(
        self,
        *,
        trace_id: str,
        name: str,
        input: Any = None,
        metadata: dict[str, Any] | None = None,
    ) -> Iterator[_RecordingSpan]:
        updates: list[dict[str, Any]] = []
        self.traces.append(
            {
                "trace_id": trace_id,
                "name": name,
                "input": input,
                "metadata": metadata,
                "updates": updates,
            }
        )
        trace_token = self._trace_id.set(trace_id)
        parent_token = self._parent.set(name)
        try:
            yield _RecordingSpan(updates)
        finally:
            self._trace_id.reset(trace_token)
            self._parent.reset(parent_token)

    @contextmanager
    def span(
        self, name: str, *, metadata: dict[str, Any] | None = None
    ) -> Iterator[_RecordingSpan]:
        updates: list[dict[str, Any]] = []
        self.spans.append(
            {
                "trace_id": self._trace_id.get(),
                "name": name,
                "parent": self._parent.get(),
                "metadata": metadata,
                "updates": updates,
            }
        )
        token = self._parent.set(name)
        try:
            yield _RecordingSpan(updates)
        finally:
            self._parent.reset(token)


def final_trace_output(tracer: RecordingTracer, trace_id: str) -> dict[str, Any]:
    """The last non-None update_trace output — Langfuse merges updates, so
    the final output is what a REST trace fetch would return."""
    trace = next(t for t in tracer.traces if t["trace_id"] == trace_id)
    outputs = [
        u["update_trace"]["output"]
        for u in trace["updates"]
        if "update_trace" in u and u["update_trace"]["output"] is not None
    ]
    return outputs[-1]


class RecordedTraceReader:
    """Reads the final trace output from a RecordingTracer — the CI counterpart
    of the live LangfuseTraceReader (same retrieved_document_ids contract)."""

    def __init__(self, tracer: RecordingTracer) -> None:
        self._tracer = tracer

    async def retrieved_document_ids(self, trace_id: str) -> list[str]:
        return list(final_trace_output(self._tracer, trace_id)["retrieved_document_ids"])


class RecordingRunRecorder:
    """In-memory RunRecorder: records per-item scores and final reports so
    tests can assert what a live run would post to Langfuse."""

    def __init__(self) -> None:
        self.items: list[tuple[EvalItem, ItemScore]] = []
        self.reports: list[RunReport] = []

    async def record_item(self, item: EvalItem, score: ItemScore) -> None:
        self.items.append((item, score))

    async def finalize(self, report: RunReport) -> None:
        self.reports.append(report)


class ScriptedLLM:
    """Returns canned raw outputs in order; records every prompt and schema.
    Shared by the seam-3 repair tests and the seam-1 verifier/retry tests."""

    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)
        self.prompts: list[str] = []
        self.schemas: list[dict[str, Any]] = []

    @property
    def calls(self) -> int:
        return len(self.prompts)

    async def generate(self, prompt: str, json_schema: dict[str, Any]) -> str:
        self.prompts.append(prompt)
        self.schemas.append(json_schema)
        return self.responses.pop(0)

    async def aclose(self) -> None:
        pass


class BrokenLLM:
    """Transport failure on every call — the 503 path, not abstention."""

    async def generate(self, prompt: str, json_schema: dict[str, Any]) -> str:
        raise LLMError("generation request failed")

    async def aclose(self) -> None:
        pass
