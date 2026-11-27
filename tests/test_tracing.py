"""Tracing (FR-17/FR-18) at the agreed seams.

Seam 1: a query produces ONE trace whose id is the response trace_id (and the
X-Request-ID), carrying every FR-17 span. Seam 2: an ingestion job produces
parse/chunk/embed/upsert spans and surfaces its trace_id through the jobs API.
The RecordingTracer stands in for Langfuse exactly like the scripted provider
fakes stand in for Ollama — CI never touches a Langfuse server. Log hygiene
(AC-9) is proven over the same real upload → ingest → query path.
"""

import asyncio
import json
import time
from collections.abc import Iterator
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.config import Settings
from app.db.models import Tenant
from app.providers import EMBEDDING_DIM
from app.security import build_principals
from app.worker import ingest_document
from tests.conftest import (
    RecordingTracer,
    app_client,
    final_trace_output,
    post_upload,
    token_for,
    worker_ctx,
)

TENANT_T = uuid4()

# Distinctive sentinel: the hygiene test asserts none of this text ever
# reaches a log line, in any event, on any path.
SENTINEL_TEXT = b"Zephyrwind Holdings reports sentinel revenue of 424242 dollars for fiscal 2024.\n"
SENTINEL_QUESTION = "What is the sentinel revenue of Zephyrwind Holdings?"


@pytest.fixture(scope="module")
def tracing_corpus(
    stack_settings: Settings, jwt_keypair: tuple[str, str], tenants: None
) -> Iterator[Settings]:
    settings = stack_settings.model_copy(
        update={"jwt_public_key": jwt_keypair[1], "provider_mode": "fake"}
    )

    async def _setup() -> None:
        owner = create_async_engine(settings.migration_database_url)
        try:
            async with AsyncSession(owner) as session, session.begin():
                session.add(Tenant(id=TENANT_T, name="Tracing tenant"))
        finally:
            await owner.dispose()
        async with app_client(settings) as client:
            token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_T))
            upload = await post_upload(
                client,
                token,
                content=SENTINEL_TEXT,
                filename="zephyrwind.txt",
                title="Zephyrwind annual report",
            )
            assert upload.status_code == 202
            engine = create_async_engine(settings.database_url)
            try:
                await ingest_document(worker_ctx(engine, settings), upload.json()["job_id"])
            finally:
                await engine.dispose()

    asyncio.run(_setup())
    yield settings


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_query_produces_one_trace_with_all_fr17_spans(
    tracing_corpus: Settings, jwt_keypair: tuple[str, str]
) -> None:
    recorder = RecordingTracer()
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_T))
    async with app_client(tracing_corpus, tracer=recorder) as client:
        response = await client.post(
            "/v1/query", json={"question": SENTINEL_QUESTION}, headers=auth(token)
        )
    assert response.status_code == 200
    body = response.json()
    assert body["abstained"] is False
    trace_id = body["trace_id"]
    assert trace_id == response.headers["X-Request-ID"]
    # Exactly one trace, and it is the one the response advertises.
    assert [t["trace_id"] for t in recorder.traces] == [trace_id]
    spans = [s for s in recorder.spans if s["trace_id"] == trace_id]
    names = {s["name"] for s in spans}
    assert {"auth", "retrieve_dense", "retrieve_keyword", "fuse", "generate", "verify"} <= names
    # Rerank is off by default: its span must be absent, not empty.
    assert "rerank" not in names
    # Every span nests under the query root (no orphans, no second trace).
    assert all(s["parent"] is not None for s in spans)


async def test_rerank_span_present_only_when_enabled(
    tracing_corpus: Settings, jwt_keypair: tuple[str, str]
) -> None:
    settings = tracing_corpus.model_copy(update={"rerank_enabled": True})
    recorder = RecordingTracer()
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_T))
    async with app_client(settings, tracer=recorder) as client:
        response = await client.post(
            "/v1/query", json={"question": SENTINEL_QUESTION}, headers=auth(token)
        )
    assert response.status_code == 200
    trace_id = response.json()["trace_id"]
    spans = [s for s in recorder.spans if s["trace_id"] == trace_id]
    names = [s["name"] for s in spans]
    assert "rerank" in names
    # The slot sits between fusion and generation, in path order.
    assert names.index("fuse") < names.index("rerank") < names.index("generate")


async def test_ingest_job_trace_spans_and_job_status_trace_id(
    tracing_corpus: Settings, jwt_keypair: tuple[str, str]
) -> None:
    recorder = RecordingTracer()
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_T))
    # Unique bytes: the session DB dedups identical content per tenant.
    content = SENTINEL_TEXT + b"\n" + uuid4().hex.encode()
    async with app_client(tracing_corpus, tracer=recorder) as client:
        upload = await post_upload(client, token, content=content, filename="zephyrwind-update.txt")
        assert upload.status_code == 202
        job_id = upload.json()["job_id"]
        engine = create_async_engine(tracing_corpus.database_url)
        try:
            await ingest_document(worker_ctx(engine, tracing_corpus, tracer=recorder), job_id)
        finally:
            await engine.dispose()
        job = await client.get(f"/v1/jobs/{job_id}", headers=auth(token))
    assert job.status_code == 200
    assert job.json()["status"] == "ready"
    trace_id = job.json()["trace_id"]
    assert trace_id
    # One trace for the job, and the API surfaces exactly that id.
    assert [t["trace_id"] for t in recorder.traces] == [trace_id]
    spans = [s for s in recorder.spans if s["trace_id"] == trace_id]
    assert {"parse", "chunk", "embed", "upsert"} <= {s["name"] for s in spans}
    assert all(s["parent"] is not None for s in spans)


async def test_log_hygiene_json_ids_and_no_document_text(
    tracing_corpus: Settings,
    jwt_keypair: tuple[str, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """AC-9: every line JSON; request lines carry request_id/tenant_id/trace_id,
    job lines carry job_id/document_id/tenant_id/trace_id; and NO document text
    or raw prompt anywhere — proven over the real upload → ingest → answered
    query → abstained query path with a distinctive sentinel document."""
    capsys.readouterr()  # discard fixture-setup output
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_T))
    content = SENTINEL_TEXT + b"\n" + uuid4().hex.encode()
    async with app_client(tracing_corpus) as client:
        upload = await post_upload(client, token, content=content, filename="hygiene.txt")
        assert upload.status_code == 202
        job_id = upload.json()["job_id"]
        engine = create_async_engine(tracing_corpus.database_url)
        try:
            await ingest_document(worker_ctx(engine, tracing_corpus), job_id)
        finally:
            await engine.dispose()
        answered = await client.post(
            "/v1/query", json={"question": SENTINEL_QUESTION}, headers=auth(token)
        )
        abstained = await client.post(
            "/v1/query",
            json={"question": "What is the xylophone allowance for the offsite?"},
            headers=auth(token),
        )
    assert answered.status_code == abstained.status_code == 200
    assert answered.json()["abstained"] is False
    assert abstained.json()["abstained"] is True

    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert lines
    entries = [json.loads(line) for line in lines]  # every line is JSON
    assert all("event" in entry and "timestamp" in entry for entry in entries)

    request_entries = [e for e in entries if e.get("event") == "http_request"]
    assert request_entries
    for entry in request_entries:
        assert entry["request_id"] == entry["trace_id"]
        if entry["path"].startswith("/v1/"):
            assert entry["tenant_id"] == str(TENANT_T)

    job_entries = [e for e in entries if "job_id" in e]
    assert job_entries
    for entry in job_entries:
        assert entry["job_id"] == job_id
        assert entry["tenant_id"] == str(TENANT_T)
        assert entry["document_id"]
        assert entry["trace_id"]

    blob = "\n".join(lines)
    assert "Zephyrwind" not in blob  # document text (also in the question)
    assert "424242" not in blob  # the sentinel figure
    assert "due-diligence assistant" not in blob  # PROMPT_RULES fragment
    assert "Question:" not in blob  # numbered-source prompt line
    assert "chunk_id=" not in blob  # prompt source headers


async def test_trace_output_carries_retrieved_document_ids(
    tracing_corpus: Settings, jwt_keypair: tuple[str, str]
) -> None:
    """Ticket 12: the eval runner reads the top-k retrieved document ids from
    the query trace (ids only, AC-9) — on answered AND abstained paths."""
    recorder = RecordingTracer()
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_T))
    async with app_client(tracing_corpus, tracer=recorder) as client:
        answered = await client.post(
            "/v1/query", json={"question": SENTINEL_QUESTION}, headers=auth(token)
        )
        abstained = await client.post(
            "/v1/query",
            json={"question": "What is the xylophone allowance for the offsite?"},
            headers=auth(token),
        )
    assert answered.status_code == abstained.status_code == 200
    answered_body = answered.json()
    assert answered_body["abstained"] is False
    output = final_trace_output(recorder, answered_body["trace_id"])
    retrieved = output["retrieved_document_ids"]
    assert isinstance(retrieved, list) and retrieved
    cited_docs = {c["document_id"] for c in answered_body["citations"]}
    assert cited_docs <= set(retrieved)
    # Ticket 13: the judge's context join — top-k chunk ids, ids only (AC-9).
    chunk_ids = output["retrieved_chunk_ids"]
    assert isinstance(chunk_ids, list) and chunk_ids
    assert {c["chunk_id"] for c in answered_body["citations"]} <= set(chunk_ids)

    abstained_body = abstained.json()
    assert abstained_body["abstained"] is True
    abstained_output = final_trace_output(recorder, abstained_body["trace_id"])
    assert isinstance(abstained_output["retrieved_document_ids"], list)
    assert isinstance(abstained_output["retrieved_chunk_ids"], list)


async def test_no_sources_abstention_records_empty_retrieval(
    tracing_corpus: Settings, jwt_keypair: tuple[str, str]
) -> None:
    recorder = RecordingTracer()
    # A tenant with no documents: retrieval is empty.
    token = token_for("user-b", jwt_keypair[0], tenant_id=str(uuid4()))
    async with app_client(tracing_corpus, tracer=recorder) as client:
        response = await client.post(
            "/v1/query", json={"question": SENTINEL_QUESTION}, headers=auth(token)
        )
    assert response.status_code == 200
    body = response.json()
    assert body["abstained"] is True
    output = final_trace_output(recorder, body["trace_id"])
    assert output["retrieved_document_ids"] == []
    assert output["retrieved_chunk_ids"] == []


async def test_query_unaffected_when_langfuse_is_down(
    tracing_corpus: Settings, jwt_keypair: tuple[str, str]
) -> None:
    """The REAL LangfuseTracer against an unreachable host: the SDK exports in
    background threads, so the answer path must not block or fail. No tracer
    override here — this exercises the production wiring, minus the server."""
    settings = tracing_corpus.model_copy(
        update={
            "langfuse_enabled": True,
            # Nothing listens on the discard port; connects fail immediately.
            "langfuse_host": "http://127.0.0.1:9",
            # Unique key: the SDK keeps one singleton per public key.
            "langfuse_public_key": f"pk-lf-down-{uuid4().hex}",
            "langfuse_secret_key": "sk-lf-down",
        }
    )
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_T))
    started = time.monotonic()
    async with app_client(settings) as client:
        response = await client.post(
            "/v1/query", json={"question": SENTINEL_QUESTION}, headers=auth(token)
        )
    elapsed = time.monotonic() - started
    assert response.status_code == 200
    assert response.json()["abstained"] is False
    assert response.json()["trace_id"] == response.headers["X-Request-ID"]
    # Includes lifespan shutdown (SDK flush + thread join): export failure
    # must never hold the request path or the app lifecycle hostage.
    assert elapsed < 10.0


async def test_auth_and_embed_query_spans_carry_id_count_payloads(
    tracing_corpus: Settings, jwt_keypair: tuple[str, str]
) -> None:
    """Every FR-17 span carries an AC-9-safe payload (ids/counts/model names,
    never text): auth -> role + principal_count, embed_query -> dim + model, so
    no span reads as empty in the trace tree."""
    recorder = RecordingTracer()
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_T))
    async with app_client(tracing_corpus, tracer=recorder) as client:
        response = await client.post(
            "/v1/query", json={"question": SENTINEL_QUESTION}, headers=auth(token)
        )
    assert response.status_code == 200
    trace_id = response.json()["trace_id"]
    spans = {s["name"]: s for s in recorder.spans if s["trace_id"] == trace_id}

    def span_output(name: str) -> dict[str, object]:
        outputs = [
            u["update"]["output"]
            for u in spans[name]["updates"]
            if "update" in u and u["update"]["output"] is not None
        ]
        assert outputs, f"{name} span recorded no output"
        return outputs[-1]

    auth_out = span_output("auth")
    assert auth_out["role"] == "member"
    assert auth_out["principal_count"] == len(build_principals("member-a", ["research"]))
    embed_out = span_output("embed_query")
    assert embed_out["dim"] == EMBEDDING_DIM
    assert embed_out["model"] == tracing_corpus.embed_model
