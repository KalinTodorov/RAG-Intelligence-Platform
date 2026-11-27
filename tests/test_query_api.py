"""Seam 1: POST /v1/query — the full grounded-answer contract.

Real Postgres + Redis + SeaweedFS (testcontainers), deterministic fake
providers. The corpus lives under DEDICATED tenants (persona claim sets minted
with a tenant_id override) so exact assertions are not polluted by other
modules' uploads into the shared persona tenants. Documents go through the
real upload API and the real ingest callable (fake embedder), then queries run
through the real app — the tracer bullet end to end.
"""

import asyncio
import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.config import Settings
from app.db.models import Chunk, Tenant
from app.db.session import tenant_session
from app.providers import EmbedderError, RerankerError
from app.retrieval import RetrievedChunk
from app.worker import ingest_document
from tests.conftest import (
    BrokenLLM,
    RecordingTracer,
    ScriptedLLM,
    app_client,
    final_trace_output,
    post_upload,
    token_for,
    worker_ctx,
)

TENANT_Q = uuid4()
EMPTY_TENANT = uuid4()
# The real 10-K gets its own tenant: its ~100 chunks would otherwise shift
# RRF ranks for the small-corpus tests running after it.
TENANT_F = uuid4()

PUBLIC_TEXT = (
    b"Revenue grew to twelve billion dollars in fiscal 2024.\n"
    b"\f\n"
    b"The board approved a share repurchase program of eight billion dollars.\n"
)
RESTRICTED_TEXT = (
    b"The merger target valuation is nine billion dollars. Exclusivity expires in March."
)

REVENUE_QUESTION = "What was the revenue in fiscal 2024?"
MERGER_QUESTION = "What is the merger target valuation?"


@dataclass(frozen=True)
class QueryCorpus:
    settings: Settings
    public_doc: UUID
    restricted_doc: UUID
    public_chunks: list[UUID]
    restricted_chunks: list[UUID]


@pytest.fixture(scope="module")
def query_corpus(
    stack_settings: Settings, jwt_keypair: tuple[str, str], tenants: None
) -> Iterator[QueryCorpus]:
    settings = stack_settings.model_copy(
        update={"jwt_public_key": jwt_keypair[1], "provider_mode": "fake"}
    )

    async def _setup() -> QueryCorpus:
        owner = create_async_engine(settings.migration_database_url)
        try:
            async with AsyncSession(owner) as session, session.begin():
                session.add_all(
                    [
                        Tenant(id=TENANT_Q, name="Query tenant"),
                        Tenant(id=EMPTY_TENANT, name="Empty"),
                        Tenant(id=TENANT_F, name="Filing tenant"),
                    ]
                )
        finally:
            await owner.dispose()

        async with app_client(settings) as client:
            member = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_Q))
            admin = token_for("admin-a", jwt_keypair[0], tenant_id=str(TENANT_Q))
            public = await post_upload(
                client,
                member,
                content=PUBLIC_TEXT,
                filename="annual-report.txt",
                title="Alpha annual report",
            )
            restricted = await post_upload(
                client,
                admin,
                content=RESTRICTED_TEXT,
                filename="merger-memo.txt",
                title="Confidential merger memo",
                visibility="restricted",
                allowed_principals="group:deal-confidential",
            )
            assert public.status_code == restricted.status_code == 202

            engine = create_async_engine(settings.database_url)
            try:
                ctx = worker_ctx(engine, settings)
                for body in (public.json(), restricted.json()):
                    await ingest_document(ctx, body["job_id"])
                # App role + tenant setting: without it RLS fails closed to 0 rows.
                async with tenant_session(engine, TENANT_Q) as session:
                    rows = (
                        await session.execute(
                            select(Chunk.id, Chunk.document_id).where(
                                Chunk.document_id.in_(
                                    [
                                        UUID(public.json()["document_id"]),
                                        UUID(restricted.json()["document_id"]),
                                    ]
                                )
                            )
                        )
                    ).all()
            finally:
                await engine.dispose()

        public_doc = UUID(public.json()["document_id"])
        restricted_doc = UUID(restricted.json()["document_id"])
        return QueryCorpus(
            settings=settings,
            public_doc=public_doc,
            restricted_doc=restricted_doc,
            public_chunks=[cid for cid, did in rows if did == public_doc],
            restricted_chunks=[cid for cid, did in rows if did == restricted_doc],
        )

    yield asyncio.run(_setup())


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_member_gets_answer_with_verified_citations(
    query_corpus: QueryCorpus, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_Q))
    async with app_client(query_corpus.settings) as client:
        response = await client.post(
            "/v1/query", json={"question": REVENUE_QUESTION}, headers=auth(token)
        )
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"answer", "abstained", "citations", "trace_id"}
    assert body["abstained"] is False
    assert body["answer"]
    assert body["trace_id"] == response.headers["X-Request-ID"]
    assert len(body["citations"]) == 1
    citation = body["citations"][0]
    assert set(citation) == {"chunk_id", "document_id", "title", "page_start", "page_end", "quote"}
    assert citation["document_id"] == str(query_corpus.public_doc)
    assert citation["title"] == "Alpha annual report"
    assert UUID(citation["chunk_id"]) in query_corpus.public_chunks
    # Hand-worked from the fixture text: page 1 sentence, chunk spans pages 1-2.
    assert citation["quote"] == "Revenue grew to twelve billion dollars in fiscal 2024."
    assert (citation["page_start"], citation["page_end"]) == (1, 2)


async def test_outsider_abstains_on_restricted_only_answer_but_insider_gets_it(
    query_corpus: QueryCorpus, jwt_keypair: tuple[str, str]
) -> None:
    outsider = token_for("outsider", jwt_keypair[0], tenant_id=str(TENANT_Q))
    insider = token_for("insider", jwt_keypair[0], tenant_id=str(TENANT_Q))
    async with app_client(query_corpus.settings) as client:
        outside = await client.post(
            "/v1/query", json={"question": MERGER_QUESTION}, headers=auth(outsider)
        )
        inside = await client.post(
            "/v1/query", json={"question": MERGER_QUESTION}, headers=auth(insider)
        )
    assert outside.status_code == inside.status_code == 200
    # The answer exists only in the restricted memo: silence, never a guess,
    # and never a paraphrase of the restricted text.
    assert outside.json()["abstained"] is True
    assert outside.json()["citations"] == []
    assert outside.json()["answer"]
    assert "nine billion" not in outside.json()["answer"]
    assert inside.json()["abstained"] is False
    (citation,) = inside.json()["citations"]
    assert citation["document_id"] == str(query_corpus.restricted_doc)
    assert citation["title"] == "Confidential merger memo"
    assert citation["quote"] == "The merger target valuation is nine billion dollars."


async def test_member_asks_a_question_over_the_committed_10k_fixture(
    query_corpus: QueryCorpus, jwt_keypair: tuple[str, str]
) -> None:
    """The real corpus path: committed AAPL 10-K HTML → upload → ingest →
    query. The cover-page chunk carries every question keyword in both legs,
    so it ranks first; the fake quotes it verbatim."""
    filing = (Path(__file__).parent / "fixtures" / "filings" / "aapl-20240928.htm").read_bytes()
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_F))
    async with app_client(query_corpus.settings) as client:
        upload = await post_upload(
            client,
            token,
            content=filing,
            filename="aapl-20240928.htm",
            title="Apple 2024 Form 10-K",
        )
        assert upload.status_code == 202
        document_id = UUID(upload.json()["document_id"])
        engine = create_async_engine(query_corpus.settings.database_url)
        try:
            ctx = worker_ctx(engine, query_corpus.settings)
            await ingest_document(ctx, upload.json()["job_id"])
            async with tenant_session(engine, TENANT_F) as session:
                chunk_texts = dict(
                    (
                        await session.execute(
                            select(Chunk.id, Chunk.text).where(Chunk.document_id == document_id)
                        )
                    ).all()
                )
        finally:
            await engine.dispose()
        response = await client.post(
            "/v1/query",
            json={"question": "When did Apple's fiscal year end in 2024?"},
            headers=auth(token),
        )
    assert response.status_code == 200
    body = response.json()
    assert body["abstained"] is False
    assert body["citations"]
    for citation in body["citations"]:
        assert citation["document_id"] == str(document_id)
        assert citation["title"] == "Apple 2024 Form 10-K"
        assert citation["quote"]
        # Independent oracle: the quote literally exists in the cited chunk
        # (raw substring — no normalization recomputed from the verifier).
        assert citation["quote"] in chunk_texts[UUID(citation["chunk_id"])]


async def test_empty_retrieval_abstains_with_explanation(
    query_corpus: QueryCorpus, jwt_keypair: tuple[str, str]
) -> None:
    # A tenant with no documents at all: both retrieval legs are empty.
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(EMPTY_TENANT))
    async with app_client(query_corpus.settings) as client:
        response = await client.post(
            "/v1/query", json={"question": REVENUE_QUESTION}, headers=auth(token)
        )
    assert response.status_code == 200
    body = response.json()
    assert body["abstained"] is True
    assert body["citations"] == []
    assert body["answer"]


async def test_unanswerable_question_abstains_even_with_authorized_chunks(
    query_corpus: QueryCorpus, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_Q))
    async with app_client(query_corpus.settings) as client:
        response = await client.post(
            "/v1/query",
            json={"question": "What is the xylophone allowance for the offsite?"},
            headers=auth(token),
        )
    assert response.status_code == 200
    body = response.json()
    assert body["abstained"] is True
    assert body["citations"] == []
    assert body["answer"]


async def test_cross_tenant_query_never_cites_another_tenants_documents(
    query_corpus: QueryCorpus, jwt_keypair: tuple[str, str]
) -> None:
    token = token_for("user-b", jwt_keypair[0])  # the real tenant B
    async with app_client(query_corpus.settings) as client:
        response = await client.post(
            "/v1/query", json={"question": REVENUE_QUESTION}, headers=auth(token)
        )
    assert response.status_code == 200
    foreign = {str(query_corpus.public_doc), str(query_corpus.restricted_doc)}
    assert all(c["document_id"] not in foreign for c in response.json()["citations"])


NARROWING_CASES = [
    ("member-a", "public", REVENUE_QUESTION, False),
    ("insider", "restricted", MERGER_QUESTION, False),
    ("outsider", "restricted", MERGER_QUESTION, True),  # unauthorized id contributes nothing
    ("member-a", "unknown", REVENUE_QUESTION, True),
]


@pytest.mark.parametrize(
    ("persona", "doc", "question", "abstained"),
    NARROWING_CASES,
    ids=[f"{p}-{d}" for p, d, _, _ in NARROWING_CASES],
)
async def test_document_ids_narrowing_holds_through_the_full_path(
    query_corpus: QueryCorpus,
    jwt_keypair: tuple[str, str],
    persona: str,
    doc: str,
    question: str,
    abstained: bool,
) -> None:
    doc_id = {
        "public": query_corpus.public_doc,
        "restricted": query_corpus.restricted_doc,
        "unknown": uuid4(),
    }[doc]
    token = token_for(persona, jwt_keypair[0], tenant_id=str(TENANT_Q))
    async with app_client(query_corpus.settings) as client:
        response = await client.post(
            "/v1/query",
            json={"question": question, "document_ids": [str(doc_id)]},
            headers=auth(token),
        )
    assert response.status_code == 200
    body = response.json()
    assert body["abstained"] is abstained
    if not abstained:
        assert all(c["document_id"] == str(doc_id) for c in body["citations"])
    else:
        assert body["citations"] == []


# --- scripted providers: verifier rejection, repair retry, transport errors --


def grounded_json(chunk_id: UUID, quote: str) -> str:
    return json.dumps({"answer": quote, "claims": [{"chunk_ids": [str(chunk_id)], "quote": quote}]})


REVENUE_QUOTE = "Revenue grew to twelve billion dollars in fiscal 2024."


async def test_fabricated_chunk_id_from_llm_is_rejected_end_to_end(
    query_corpus: QueryCorpus, jwt_keypair: tuple[str, str]
) -> None:
    llm = ScriptedLLM([grounded_json(uuid4(), REVENUE_QUOTE)])
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_Q))
    async with app_client(query_corpus.settings, llm=llm) as client:
        response = await client.post(
            "/v1/query", json={"question": REVENUE_QUESTION}, headers=auth(token)
        )
    assert response.status_code == 200
    assert response.json()["abstained"] is True
    assert response.json()["citations"] == []


async def test_altered_quote_from_llm_is_rejected_end_to_end(
    query_corpus: QueryCorpus, jwt_keypair: tuple[str, str]
) -> None:
    altered = "Revenue grew to thirteen billion dollars in fiscal 2024."
    llm = ScriptedLLM([grounded_json(query_corpus.public_chunks[0], altered)])
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_Q))
    async with app_client(query_corpus.settings, llm=llm) as client:
        response = await client.post(
            "/v1/query", json={"question": REVENUE_QUESTION}, headers=auth(token)
        )
    assert response.status_code == 200
    assert response.json()["abstained"] is True
    assert response.json()["citations"] == []


async def test_mixed_claims_keep_only_the_verifiable_citation(
    query_corpus: QueryCorpus, jwt_keypair: tuple[str, str]
) -> None:
    mixed = json.dumps(
        {
            "answer": REVENUE_QUOTE,
            "claims": [
                {"chunk_ids": [str(uuid4())], "quote": REVENUE_QUOTE},
                {"chunk_ids": [str(query_corpus.public_chunks[0])], "quote": REVENUE_QUOTE},
            ],
        }
    )
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_Q))
    async with app_client(query_corpus.settings, llm=ScriptedLLM([mixed])) as client:
        response = await client.post(
            "/v1/query", json={"question": REVENUE_QUESTION}, headers=auth(token)
        )
    assert response.status_code == 200
    body = response.json()
    assert body["abstained"] is False
    assert [UUID(c["chunk_id"]) for c in body["citations"]] == query_corpus.public_chunks


async def test_invalid_output_gets_one_repair_retry_then_answer(
    query_corpus: QueryCorpus, jwt_keypair: tuple[str, str]
) -> None:
    llm = ScriptedLLM(["not json", grounded_json(query_corpus.public_chunks[0], REVENUE_QUOTE)])
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_Q))
    async with app_client(query_corpus.settings, llm=llm) as client:
        response = await client.post(
            "/v1/query", json={"question": REVENUE_QUESTION}, headers=auth(token)
        )
    assert response.status_code == 200
    assert response.json()["abstained"] is False
    assert llm.calls == 2


async def test_persistent_invalid_output_abstains_after_one_retry(
    query_corpus: QueryCorpus, jwt_keypair: tuple[str, str]
) -> None:
    llm = ScriptedLLM(["bad", "still bad"])
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_Q))
    async with app_client(query_corpus.settings, llm=llm) as client:
        response = await client.post(
            "/v1/query", json={"question": REVENUE_QUESTION}, headers=auth(token)
        )
    assert response.status_code == 200
    assert response.json()["abstained"] is True
    assert response.json()["citations"] == []
    assert llm.calls == 2  # never a third attempt


class BrokenEmbedder:
    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        raise EmbedderError("embedding request failed")

    async def embed_query(self, text: str) -> list[float]:
        raise EmbedderError("embedding request failed")

    async def aclose(self) -> None:
        pass


@pytest.mark.parametrize("provider", ["embedder", "llm"])
async def test_provider_transport_failure_is_503_not_abstention(
    query_corpus: QueryCorpus, jwt_keypair: tuple[str, str], provider: str
) -> None:
    overrides: dict[str, Any] = (
        {"embedder": BrokenEmbedder()} if provider == "embedder" else {"llm": BrokenLLM()}
    )
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_Q))
    async with app_client(query_corpus.settings, **overrides) as client:
        response = await client.post(
            "/v1/query", json={"question": REVENUE_QUESTION}, headers=auth(token)
        )
    assert response.status_code == 503


async def test_query_requires_a_valid_token(
    query_corpus: QueryCorpus, jwt_keypair: tuple[str, str]
) -> None:
    async with app_client(query_corpus.settings) as client:
        missing = await client.post("/v1/query", json={"question": REVENUE_QUESTION})
        invalid = await client.post(
            "/v1/query", json={"question": REVENUE_QUESTION}, headers=auth("not.a.jwt")
        )
    assert missing.status_code == invalid.status_code == 401


async def test_invalid_body_without_token_is_422_validation_precedes_auth(
    query_corpus: QueryCorpus,
) -> None:
    """Auth runs inside the handler so it gets the FR-17 auth span; FastAPI
    body validation therefore precedes it. Deliberate contract: the request
    schema is public via /docs, so 422-before-401 reveals nothing new."""
    async with app_client(query_corpus.settings) as client:
        response = await client.post("/v1/query", json={"question": ""})
    assert response.status_code == 422


@pytest.mark.parametrize(
    "body",
    [
        {"question": ""},
        {"question": "   "},
        {"question": REVENUE_QUESTION, "top_k": 0},
        {"question": REVENUE_QUESTION, "document_ids": ["not-a-uuid"]},
        {},
    ],
)
async def test_invalid_query_body_is_422(
    query_corpus: QueryCorpus, jwt_keypair: tuple[str, str], body: dict[str, Any]
) -> None:
    token = token_for("member-a", jwt_keypair[0], tenant_id=str(TENANT_Q))
    async with app_client(query_corpus.settings) as client:
        response = await client.post("/v1/query", json=body, headers=auth(token))
    assert response.status_code == 422


class ReversingReranker:
    async def rerank(
        self, question: str, chunks: Sequence[RetrievedChunk]
    ) -> Sequence[RetrievedChunk]:
        return list(reversed(chunks))

    async def aclose(self) -> None:
        pass


async def test_rerank_slot_is_applied_when_enabled(
    query_corpus: QueryCorpus, jwt_keypair: tuple[str, str]
) -> None:
    """Insider's merger question: RRF ranks the restricted chunk first (it is
    in both legs). With top_k=1 the identity slot answers; a reversing
    reranker pushes the public chunk to the top, which cannot answer — proof
    the slot really sits in the path. Default-off is covered by every other
    test in this module."""
    settings = query_corpus.settings.model_copy(update={"rerank_enabled": True})
    token = token_for("insider", jwt_keypair[0], tenant_id=str(TENANT_Q))
    body = {"question": MERGER_QUESTION, "top_k": 1}
    async with app_client(settings) as client:
        identity = await client.post("/v1/query", json=body, headers=auth(token))
    async with app_client(settings, reranker=ReversingReranker()) as client:
        reversed_ = await client.post("/v1/query", json=body, headers=auth(token))
    assert identity.status_code == reversed_.status_code == 200
    assert identity.json()["abstained"] is False
    assert identity.json()["citations"][0]["document_id"] == str(query_corpus.restricted_doc)
    assert reversed_.json()["abstained"] is True


class BrokenReranker:
    """Model failure on every call — the 503 path, not abstention."""

    async def rerank(
        self, question: str, chunks: Sequence[RetrievedChunk]
    ) -> Sequence[RetrievedChunk]:
        raise RerankerError("rerank model failed")

    async def aclose(self) -> None:
        pass


async def test_broken_reranker_is_503_not_abstention(
    query_corpus: QueryCorpus, jwt_keypair: tuple[str, str]
) -> None:
    settings = query_corpus.settings.model_copy(update={"rerank_enabled": True})
    token = token_for("insider", jwt_keypair[0], tenant_id=str(TENANT_Q))
    async with app_client(settings, reranker=BrokenReranker()) as client:
        response = await client.post(
            "/v1/query", json={"question": MERGER_QUESTION}, headers=auth(token)
        )
    assert response.status_code == 503


async def test_rerank_changes_ranking_not_membership(
    query_corpus: QueryCorpus, jwt_keypair: tuple[str, str]
) -> None:
    """The ACL invariant at the API seam: with the slot ON and a reranker
    that reverses everything, the insider's top-k retrieved DOCUMENT SET is
    exactly the rerank-off set — ranking may move, membership never does.
    The outsider still gets zero sources: rerank cannot authorize anything
    the retrieval SQL filtered out."""
    token = token_for("insider", jwt_keypair[0], tenant_id=str(TENANT_Q))
    body = {"question": MERGER_QUESTION, "top_k": 8}
    off_settings = query_corpus.settings.model_copy(update={"rerank_enabled": False})
    on_settings = query_corpus.settings.model_copy(update={"rerank_enabled": True})
    off_tracer, on_tracer = RecordingTracer(), RecordingTracer()
    async with app_client(off_settings, tracer=off_tracer) as client:
        off = await client.post("/v1/query", json=body, headers=auth(token))
    async with app_client(on_settings, reranker=ReversingReranker(), tracer=on_tracer) as client:
        on = await client.post("/v1/query", json=body, headers=auth(token))
    assert off.status_code == on.status_code == 200
    off_ids = final_trace_output(off_tracer, off.json()["trace_id"])["retrieved_document_ids"]
    on_ids = final_trace_output(on_tracer, on.json()["trace_id"])["retrieved_document_ids"]
    assert set(on_ids) == set(off_ids)
    assert set(on_ids) == {str(query_corpus.public_doc), str(query_corpus.restricted_doc)}

    outsider = token_for("outsider", jwt_keypair[0], tenant_id=str(TENANT_Q))
    async with app_client(on_settings, reranker=ReversingReranker()) as client:
        response = await client.post(
            "/v1/query", json={"question": MERGER_QUESTION}, headers=auth(outsider)
        )
    assert response.status_code == 200
    assert response.json()["abstained"] is True
    assert response.json()["citations"] == []
