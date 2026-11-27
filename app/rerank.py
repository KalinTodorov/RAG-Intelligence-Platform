"""Optional cross-encoder rerank (ticket 15, spec FR-12).

The slot reorders the ALREADY-AUTHORIZED candidate set — ACL filtering
happens inside the retrieval SQL, before this module ever sees a chunk.
The ordering rule is a pure, stable descending sort that is structurally a
permutation: rerank can change ranking, never membership.

OnnxReranker runs a small in-process ONNX cross-encoder (CPU) in a worker
thread; the model loads lazily on first use so startup (and every
rerank-disabled deployment) never touches the model files. The encoder is
injectable: tests script it exactly like the scripted LLM fakes, so CI never
downloads a model.
"""

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from app.config import Settings
from app.providers import (
    FakeReranker,
    IdentityReranker,
    Reranker,
    RerankerError,
)
from app.retrieval import RetrievedChunk

MODEL_FILENAME = "model_quantized.onnx"
TOKENIZER_FILENAME = "tokenizer.json"
# MiniLM cross-encoder position embeddings cap at 512; pair truncation is
# longest_first, so a long chunk loses its tail, never the question.
MAX_LENGTH = 512


def order_by_scores(
    chunks: Sequence[RetrievedChunk], scores: Sequence[float]
) -> list[RetrievedChunk]:
    """Stable descending sort. A score-count mismatch fails loudly: silently
    dropping or duplicating chunks would break the permutation invariant."""
    if len(chunks) != len(scores):
        raise ValueError("one score per chunk is required")
    return [chunk for _, chunk in sorted(zip(scores, chunks, strict=True), key=lambda p: -p[0])]


class Encoder(Protocol):
    """Synchronous relevance scoring — the heavy half of the cross-encoder,
    run in a worker thread. One score per text, in input order."""

    def score(self, question: str, texts: Sequence[str]) -> list[float]: ...


class CrossEncoder:
    """The real ONNX inference: tokenizer + session, lazy-loaded on first
    score. Model artifacts come from scripts/download_reranker.py (SHA-256
    pinned); a missing or broken model surfaces as RerankerError upstream."""

    def __init__(self, model_dir: Path, max_length: int = MAX_LENGTH) -> None:
        self._model_dir = model_dir
        self._max_length = max_length
        self._session: ort.InferenceSession | None = None
        self._tokenizer: Tokenizer | None = None

    def _load(self) -> tuple[ort.InferenceSession, Tokenizer]:
        if self._session is None or self._tokenizer is None:
            tokenizer = Tokenizer.from_file(str(self._model_dir / TOKENIZER_FILENAME))
            tokenizer.enable_truncation(max_length=self._max_length, strategy="longest_first")
            tokenizer.enable_padding()
            self._tokenizer = tokenizer
            self._session = ort.InferenceSession(
                str(self._model_dir / MODEL_FILENAME), providers=["CPUExecutionProvider"]
            )
        return self._session, self._tokenizer

    def score(self, question: str, texts: Sequence[str]) -> list[float]:
        session, tokenizer = self._load()
        encodings = tokenizer.encode_batch([(question, text) for text in texts])
        arrays = {
            "input_ids": np.array([encoding.ids for encoding in encodings], dtype=np.int64),
            "attention_mask": np.array(
                [encoding.attention_mask for encoding in encodings], dtype=np.int64
            ),
            "token_type_ids": np.array(
                [encoding.type_ids for encoding in encodings], dtype=np.int64
            ),
        }
        feed = {model_input.name: arrays[model_input.name] for model_input in session.get_inputs()}
        logits = session.run(None, feed)[0]
        return [float(row[0]) for row in logits]


class OnnxReranker:
    """Reranker interface over the in-process cross-encoder. Construction is
    IO-free (the session loads lazily inside the worker thread)."""

    def __init__(self, model_dir: str | Path, *, encoder: Encoder | None = None) -> None:
        self._encoder: Encoder = encoder if encoder is not None else CrossEncoder(Path(model_dir))

    async def rerank(
        self, question: str, chunks: Sequence[RetrievedChunk]
    ) -> Sequence[RetrievedChunk]:
        if len(chunks) <= 1:
            return list(chunks)
        try:
            scores = await asyncio.to_thread(
                self._encoder.score, question, [chunk.text for chunk in chunks]
            )
        except Exception as exc:
            # Static message: logs/error fields stay id-only (AC-9) — never
            # the question or chunk text.
            raise RerankerError("rerank model failed") from exc
        return order_by_scores(chunks, scores)

    async def aclose(self) -> None:
        pass


def select_reranker(settings: Settings, override: Reranker | None) -> Reranker:
    """Env-only default selection (RERANK_ENABLED, PROVIDER_MODE), mirroring
    the embedder/LLM wiring: fake mode gets the deterministic stand-in so CI
    and GPU-less demos never need model files."""
    if override is not None:
        return override
    if not settings.rerank_enabled:
        return IdentityReranker()
    if settings.provider_mode == "fake":
        return FakeReranker()
    return OnnxReranker(settings.rerank_model_dir)
