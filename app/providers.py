"""Embedder providers: Ollama HTTP client + deterministic offline fake.

nomic-embed-text REQUIRES task prefixes (model card, nomic-ai/nomic-embed-text-v1.5:
"the text prompt must include a task instruction prefix"): documents embed as
"search_document: <text>", queries as "search_query: <text>". A prefix mismatch
silently lowers retrieval hit rate, so both implementations apply them here and
call sites always pass raw text.
"""

import hashlib
import math
import random
from collections.abc import Sequence
from typing import Protocol

import httpx

from app.config import EMBED_TIMEOUT_S, Settings
from app.db.models import EMBEDDING_DIM

DOCUMENT_PREFIX = "search_document: "
QUERY_PREFIX = "search_query: "


class EmbedderError(Exception):
    """The embedding call failed; transient — a retry may succeed."""


class Embedder(Protocol):
    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...

    async def aclose(self) -> None: ...


class OllamaEmbedder:
    def __init__(
        self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._model = settings.embed_model
        self._client = httpx.AsyncClient(
            base_url=settings.ollama_base_url, timeout=EMBED_TIMEOUT_S, transport=transport
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return await self._embed([DOCUMENT_PREFIX + text for text in texts])

    async def embed_query(self, text: str) -> list[float]:
        vectors = await self._embed([QUERY_PREFIX + text])
        return vectors[0]

    async def _embed(self, inputs: list[str]) -> list[list[float]]:
        try:
            response = await self._client.post(
                "/api/embed", json={"model": self._model, "input": inputs}
            )
            response.raise_for_status()
            vectors = response.json()["embeddings"]
            if not isinstance(vectors, list) or len(vectors) != len(inputs):
                raise ValueError("unexpected embeddings shape")
            result = [[float(value) for value in vector] for vector in vectors]
            if any(len(vector) != EMBEDDING_DIM for vector in result):
                raise ValueError(f"expected {EMBEDDING_DIM}-dimensional embeddings")
            return result
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            # Message carries no document text (logs/error fields stay id-only).
            raise EmbedderError("embedding request failed") from exc


class FakeEmbedder:
    """Deterministic offline vectors for tests/CI: sha256-seeded, L2-normalized.

    Prefixes are applied exactly like the Ollama client, so document and query
    vectors of the same text differ — mirroring the real model's task asymmetry.
    """

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(DOCUMENT_PREFIX + text) for text in texts]

    async def embed_query(self, text: str) -> list[float]:
        return self._vector(QUERY_PREFIX + text)

    async def aclose(self) -> None:
        pass

    @staticmethod
    def _vector(text: str) -> list[float]:
        seed = int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")
        rng = random.Random(seed)  # noqa: S311 - deterministic test vectors, not security
        values = [rng.gauss(0.0, 1.0) for _ in range(EMBEDDING_DIM)]
        norm = math.sqrt(sum(value * value for value in values))
        return [value / norm for value in values]
