"""Provider unit tests: Ollama request shape via MockTransport (no network, no
Ollama — CI-safe) and fake-embedder determinism. Prefix literals come from the
nomic-embed-text-v1.5 model card, not from the implementation's constants.
"""

import json
import math
from collections.abc import Callable
from contextlib import aclosing
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.db.models import EMBEDDING_DIM
from app.providers import Embedder, EmbedderError, FakeEmbedder, OllamaEmbedder

Handler = Callable[[httpx.Request], httpx.Response]


def make_embedder(handler: Handler) -> OllamaEmbedder:
    return OllamaEmbedder(Settings(), transport=httpx.MockTransport(handler))


def ok_handler(vectors: list[list[float]]) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"embeddings": vectors})

    return handler


async def test_ollama_embed_documents_sends_prefixed_batch() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200, json={"embeddings": [[0.1] * EMBEDDING_DIM, [0.2] * EMBEDDING_DIM]}
        )

    async with aclosing(make_embedder(handler)) as embedder:
        vectors = await embedder.embed_documents(["alpha", "beta"])

    assert captured["url"] == "http://localhost:11434/api/embed"
    assert captured["body"] == {
        "model": "nomic-embed-text",
        "input": ["search_document: alpha", "search_document: beta"],
    }
    assert vectors == [[0.1] * EMBEDDING_DIM, [0.2] * EMBEDDING_DIM]


async def test_ollama_embed_query_sends_query_prefix() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"embeddings": [[0.3] * EMBEDDING_DIM]})

    async with aclosing(make_embedder(handler)) as embedder:
        vector = await embedder.embed_query("What was fiscal 2025 revenue?")

    assert captured["body"] == {
        "model": "nomic-embed-text",
        "input": ["search_query: What was fiscal 2025 revenue?"],
    }
    assert vector == [0.3] * EMBEDDING_DIM


async def test_ollama_http_error_raises_embedder_error() -> None:
    async with aclosing(make_embedder(lambda request: httpx.Response(500))) as embedder:
        with pytest.raises(EmbedderError):
            await embedder.embed_documents(["alpha"])


async def test_ollama_connection_error_raises_embedder_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    async with aclosing(make_embedder(handler)) as embedder:
        with pytest.raises(EmbedderError):
            await embedder.embed_query("alpha")


@pytest.mark.parametrize(
    "body",
    [
        {"oops": 1},
        {"embeddings": "not-a-list"},
        {"embeddings": [[0.1] * EMBEDDING_DIM]},
        {"embeddings": [[0.1] * 10, [0.2] * 10]},
        {"embeddings": [["not-a-number"] * EMBEDDING_DIM]},
    ],
)
async def test_ollama_malformed_response_raises_embedder_error(body: dict[str, Any]) -> None:
    async with aclosing(make_embedder(ok_handler(body))) as embedder:  # type: ignore[arg-type]
        with pytest.raises(EmbedderError):
            await embedder.embed_documents(["alpha", "beta"])


async def test_fake_embedder_is_deterministic_and_normalized() -> None:
    fake: Embedder = FakeEmbedder()
    first = await fake.embed_documents(["hello world"])
    second = await FakeEmbedder().embed_documents(["hello world"])
    assert first == second
    vector = first[0]
    assert len(vector) == EMBEDDING_DIM
    assert math.isclose(math.sqrt(sum(x * x for x in vector)), 1.0, rel_tol=1e-9)
    other = await fake.embed_documents(["different text"])
    assert other[0] != vector


async def test_fake_embedder_applies_task_prefixes() -> None:
    fake: Embedder = FakeEmbedder()
    document = (await fake.embed_documents(["same text"]))[0]
    query = await fake.embed_query("same text")
    assert document != query
