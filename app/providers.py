"""Model providers: one Ollama HTTP client + deterministic offline fakes.

Spec (locked): ONE HTTP client implements both the Embedder and the LLM
interface against Ollama — OllamaProvider below.

nomic-embed-text REQUIRES task prefixes (model card, nomic-ai/nomic-embed-text-v1.5:
"the text prompt must include a task instruction prefix"): documents embed as
"search_document: <text>", queries as "search_query: <text>". A prefix mismatch
silently lowers retrieval hit rate, so both implementations apply them here and
call sites always pass raw text.
"""

import hashlib
import json
import math
import random
import re
from collections.abc import Sequence
from typing import Any, Protocol

import httpx

from app.config import OLLAMA_TIMEOUT_S, Settings
from app.db.models import EMBEDDING_DIM
from app.retrieval import RetrievedChunk

DOCUMENT_PREFIX = "search_document: "
QUERY_PREFIX = "search_query: "


class EmbedderError(Exception):
    """The embedding call failed; transient — a retry may succeed."""


class Embedder(Protocol):
    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...

    async def aclose(self) -> None: ...


class LLMError(Exception):
    """The generation call failed; transient — the API surfaces 503."""


class LLM(Protocol):
    """Prompt in, raw model text out. json_schema is passed to the provider's
    structured-output mode (Ollama format); validation happens in generation."""

    async def generate(self, prompt: str, json_schema: dict[str, Any]) -> str: ...

    async def aclose(self) -> None: ...


class RerankerError(Exception):
    """The rerank model failed; transient — the API surfaces 503."""


class Reranker(Protocol):
    """Reorders the ALREADY-AUTHORIZED candidate set; it can never introduce
    a chunk (spec: rerank changes only ranking)."""

    async def rerank(
        self, question: str, chunks: Sequence[RetrievedChunk]
    ) -> Sequence[RetrievedChunk]: ...

    async def aclose(self) -> None: ...


class IdentityReranker:
    """Pass-through slot: the default while rerank is disabled (spec)."""

    async def rerank(
        self, question: str, chunks: Sequence[RetrievedChunk]
    ) -> Sequence[RetrievedChunk]:
        return list(chunks)

    async def aclose(self) -> None:
        pass


class FakeReranker:
    """Deterministic offline reranker for tests/CI/fake-mode demos: scores by
    question-keyword overlap (the same signal FakeLLM answers with), stable
    descending. Sorting the input list is structurally a permutation."""

    async def rerank(
        self, question: str, chunks: Sequence[RetrievedChunk]
    ) -> Sequence[RetrievedChunk]:
        keywords = content_keywords(question)
        return sorted(
            chunks,
            key=lambda chunk: sum(1 for keyword in keywords if keyword in chunk.text.lower()),
            reverse=True,
        )

    async def aclose(self) -> None:
        pass


class OllamaProvider:
    """One HTTP client implementing BOTH Embedder and LLM (spec, locked).

    Generation uses JSON-schema format mode (spec amendment 4): the model is
    mechanically constrained to the schema; Pydantic still validates semantics
    downstream. temperature=0 for reproducible answers.
    """

    def __init__(
        self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._embed_model = settings.embed_model
        self._llm_model = settings.llm_model
        self._client = httpx.AsyncClient(
            base_url=settings.ollama_base_url, timeout=OLLAMA_TIMEOUT_S, transport=transport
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
                "/api/embed", json={"model": self._embed_model, "input": inputs}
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

    async def generate(self, prompt: str, json_schema: dict[str, Any]) -> str:
        try:
            response = await self._client.post(
                "/api/chat",
                json={
                    "model": self._llm_model,
                    "messages": [{"role": "user", "content": prompt}],
                    "format": json_schema,
                    "stream": False,
                    "options": {"temperature": 0},
                },
            )
            response.raise_for_status()
            content = response.json()["message"]["content"]
            if not isinstance(content, str):
                raise ValueError("unexpected chat response shape")
            return content
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            # Message carries no prompt text (logs/error fields stay id-only).
            raise LLMError("generation request failed") from exc


class FakeLLM:
    """Deterministic extractive stand-in for tests/CI/eval smoke (no GPU).

    Parses the numbered-source prompt (format shared with build_prompt),
    scores chunks by question-keyword overlap, and answers with a VERBATIM
    sentence from the best-matching chunk — so its citations always verify.
    Zero overlap (or no sources) yields empty claims: the abstention path.
    It is deliberately not semantically smart; it is reproducible.
    """

    async def generate(self, prompt: str, json_schema: dict[str, Any]) -> str:
        question = re.search(r"^Question: (.*)$", prompt, re.MULTILINE)
        keywords = content_keywords(question.group(1)) if question else set()
        blocks = re.findall(
            r"^\[\d+\] chunk_id=(\S+) \|.*?\n(.*?)(?=^\[\d+\] chunk_id=|\Z)",
            prompt,
            re.MULTILINE | re.DOTALL,
        )
        best_id: str | None = None
        best_text = ""
        best_score = 0
        for chunk_id, text in blocks:
            text = text.strip()
            score = sum(1 for keyword in keywords if keyword in text.lower())
            if score > best_score:
                best_id, best_text, best_score = chunk_id, text, score
        if best_id is None:
            return json.dumps(
                {"answer": "The provided sources do not cover this question.", "claims": []}
            )
        sentence = max(
            re.split(r"(?<=[.!?])\s+", best_text),
            key=lambda s: sum(1 for keyword in keywords if keyword in s.lower()),
        ).strip()
        return json.dumps(
            {"answer": sentence, "claims": [{"chunk_ids": [best_id], "quote": sentence}]}
        )

    async def aclose(self) -> None:
        pass


_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "did",
        "do",
        "does",
        "for",
        "from",
        "how",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "s",
        "t",
        "that",
        "the",
        "to",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
    ]
)


def content_keywords(question: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z0-9]+", question.lower())
        if len(token) > 1 and token not in _STOPWORDS
    }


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
