"""LLM provider unit tests: Ollama request shape via MockTransport (no network,
no Ollama — CI-safe) and the deterministic extractive fake. Same conventions
as test_providers.py for the embedder.
"""

import json
from collections.abc import Callable
from contextlib import aclosing
from typing import Any
from uuid import uuid4

import httpx
import pytest

from app.config import Settings
from app.generation import GeneratedAnswer, build_prompt
from app.providers import FakeLLM, LLMError, OllamaProvider
from app.retrieval import RetrievedChunk

Handler = Callable[[httpx.Request], httpx.Response]

SCHEMA: dict[str, Any] = {"type": "object", "properties": {"answer": {"type": "string"}}}


def make_llm(handler: Handler) -> OllamaProvider:
    return OllamaProvider(Settings(), transport=httpx.MockTransport(handler))


async def test_ollama_llm_sends_chat_request_with_json_schema_format() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"message": {"content": '{"answer": "ok"}'}})

    async with aclosing(make_llm(handler)) as llm:
        raw = await llm.generate("PROMPT", SCHEMA)

    assert captured["url"] == "http://localhost:11434/api/chat"
    assert captured["body"] == {
        "model": "qwen2.5:7b-instruct",
        "messages": [{"role": "user", "content": "PROMPT"}],
        "format": SCHEMA,
        "stream": False,
        "options": {"temperature": 0},
    }
    assert raw == '{"answer": "ok"}'


async def test_ollama_llm_http_error_raises_llm_error() -> None:
    async with aclosing(make_llm(lambda request: httpx.Response(500))) as llm:
        with pytest.raises(LLMError):
            await llm.generate("PROMPT", SCHEMA)


async def test_ollama_llm_connection_error_raises_llm_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    async with aclosing(make_llm(handler)) as llm:
        with pytest.raises(LLMError):
            await llm.generate("PROMPT", SCHEMA)


@pytest.mark.parametrize(
    "body",
    [
        {"oops": 1},
        {"message": {}},
        {"message": {"content": 42}},
        {"message": None},
    ],
)
async def test_ollama_llm_malformed_response_raises_llm_error(body: dict[str, Any]) -> None:
    async with aclosing(make_llm(lambda request: httpx.Response(200, json=body))) as llm:
        with pytest.raises(LLMError):
            await llm.generate("PROMPT", SCHEMA)


# --- deterministic fake ------------------------------------------------------

REVENUE_CHUNK = RetrievedChunk(
    chunk_id=uuid4(),
    document_id=uuid4(),
    title="Alpha 10-K",
    text="Revenue grew to twelve billion dollars in fiscal 2024. The board approved a buyback.",
    section="Item 7",
    page_start=1,
    page_end=2,
)
MERGER_CHUNK = RetrievedChunk(
    chunk_id=uuid4(),
    document_id=uuid4(),
    title="Confidential memo",
    text="The merger target valuation is nine billion dollars.",
    section=None,
    page_start=3,
    page_end=3,
)


async def test_fake_llm_quotes_verbatim_from_the_best_matching_chunk() -> None:
    prompt = build_prompt("What was the revenue in fiscal 2024?", [REVENUE_CHUNK, MERGER_CHUNK])
    raw = await FakeLLM().generate(prompt, SCHEMA)
    result = GeneratedAnswer.model_validate_json(raw)
    assert len(result.claims) == 1
    claim = result.claims[0]
    assert claim.chunk_ids == [REVENUE_CHUNK.chunk_id]
    # Hand-worked: the revenue sentence carries all three content keywords.
    assert claim.quote == "Revenue grew to twelve billion dollars in fiscal 2024."
    assert claim.quote in REVENUE_CHUNK.text


async def test_fake_llm_abstains_when_no_chunk_matches_the_question() -> None:
    prompt = build_prompt("What is the xylophone allowance?", [REVENUE_CHUNK, MERGER_CHUNK])
    result = GeneratedAnswer.model_validate_json(await FakeLLM().generate(prompt, SCHEMA))
    assert result.claims == []
    assert result.answer  # a short explanation, never empty


async def test_fake_llm_with_no_sources_abstains() -> None:
    prompt = build_prompt("Anything?", [])
    result = GeneratedAnswer.model_validate_json(await FakeLLM().generate(prompt, SCHEMA))
    assert result.claims == []


async def test_fake_llm_is_deterministic() -> None:
    prompt = build_prompt("What was the revenue in fiscal 2024?", [REVENUE_CHUNK, MERGER_CHUNK])
    first = await FakeLLM().generate(prompt, SCHEMA)
    second = await FakeLLM().generate(prompt, SCHEMA)
    assert first == second


async def test_fake_llm_picks_the_chunk_with_more_keyword_overlap() -> None:
    prompt = build_prompt("What is the merger target valuation?", [REVENUE_CHUNK, MERGER_CHUNK])
    result = GeneratedAnswer.model_validate_json(await FakeLLM().generate(prompt, SCHEMA))
    assert result.claims[0].chunk_ids == [MERGER_CHUNK.chunk_id]
    assert result.claims[0].quote == "The merger target valuation is nine billion dollars."
