"""Reranker (ticket 15) at the agreed seams.

Seam 3: the ordering rule is a pure function — a stable descending sort that
is structurally a PERMUTATION (rerank may change ranking, never membership:
the spec's ACL invariant). The ONNX cross-encoder is exercised through the
Reranker interface with a scripted encoder stand-in, exactly like the
scripted LLM fakes stand in for Ollama — CI never downloads a model.
Seam 1 (the query path with rerank enabled) lives in test_query_api.py and
test_tracing.py.
"""

import asyncio
from collections.abc import Sequence
from uuid import uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.config import Settings
from app.providers import FakeReranker, IdentityReranker, RerankerError
from app.rerank import OnnxReranker, order_by_scores, select_reranker
from app.retrieval import RetrievedChunk


def make_chunk(text: str = "chunk text") -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=uuid4(),
        document_id=uuid4(),
        title="doc",
        text=text,
        section=None,
        page_start=None,
        page_end=None,
    )


def test_order_by_scores_sorts_descending() -> None:
    chunks = [make_chunk("a"), make_chunk("b"), make_chunk("c")]
    assert order_by_scores(chunks, [0.1, 0.9, 0.5]) == [chunks[1], chunks[2], chunks[0]]


@given(st.lists(st.floats(allow_nan=False, allow_infinity=False), max_size=30))
def test_order_by_scores_is_a_stable_descending_permutation(scores: list[float]) -> None:
    chunks = [make_chunk(str(i)) for i in range(len(scores))]
    result = order_by_scores(chunks, scores)
    # Permutation: exactly the input chunks, no additions, no drops.
    assert sorted(c.chunk_id for c in result) == sorted(c.chunk_id for c in chunks)
    index = {chunk.chunk_id: i for i, chunk in enumerate(chunks)}
    order = [index[c.chunk_id] for c in result]
    assert [scores[i] for i in order] == sorted(scores, reverse=True)
    # Stability: equal scores keep their input order.
    assert all(
        order[a] < order[b]
        for a in range(len(order))
        for b in range(a + 1, len(order))
        if scores[order[a]] == scores[order[b]]
    )


def test_order_by_scores_rejects_a_score_count_mismatch() -> None:
    """The permutation invariant is structural: a scorer returning the wrong
    number of scores must fail loudly, never silently drop chunks."""
    with pytest.raises(ValueError):
        order_by_scores([make_chunk(), make_chunk()], [0.5])


class ScriptedEncoder:
    """Deterministic stand-in for the ONNX cross-encoder: canned scores in
    input order, records every call — the encoder counterpart of ScriptedLLM."""

    def __init__(self, scores: Sequence[float]) -> None:
        self.scores = list(scores)
        self.calls: list[tuple[str, list[str]]] = []

    def score(self, question: str, texts: Sequence[str]) -> list[float]:
        self.calls.append((question, list(texts)))
        return list(self.scores)


async def test_onnx_reranker_orders_by_encoder_scores() -> None:
    chunks = [make_chunk("alpha"), make_chunk("beta"), make_chunk("gamma")]
    encoder = ScriptedEncoder([0.2, 0.8, 0.5])
    reranker = OnnxReranker("unused-model-dir", encoder=encoder)
    result = await reranker.rerank("question", chunks)
    assert result == [chunks[1], chunks[2], chunks[0]]
    assert encoder.calls == [("question", ["alpha", "beta", "gamma"])]
    await reranker.aclose()


async def test_onnx_reranker_short_circuits_without_scoring() -> None:
    """Zero or one candidate: nothing to reorder, so the model is never
    touched (an empty retrieval must not load a 23 MB session)."""
    encoder = ScriptedEncoder([])
    reranker = OnnxReranker("unused-model-dir", encoder=encoder)
    assert await reranker.rerank("q", []) == []
    single = [make_chunk()]
    assert await reranker.rerank("q", single) == single
    assert encoder.calls == []


async def test_onnx_reranker_encoder_failure_is_a_reranker_error() -> None:
    class BrokenEncoder:
        def score(self, question: str, texts: Sequence[str]) -> list[float]:
            raise RuntimeError("session exploded")

    reranker = OnnxReranker("unused-model-dir", encoder=BrokenEncoder())
    with pytest.raises(RerankerError):
        await reranker.rerank("q", [make_chunk(), make_chunk()])


async def test_fake_reranker_is_deterministic_and_promotes_keyword_overlap() -> None:
    chunks = [
        make_chunk("The board approved a share repurchase program."),
        make_chunk("Revenue grew to twelve billion dollars in fiscal 2024."),
    ]
    reranker = FakeReranker()
    first = await reranker.rerank("What was the revenue in fiscal 2024?", chunks)
    second = await reranker.rerank("What was the revenue in fiscal 2024?", chunks)
    assert first == second
    assert first == [chunks[1], chunks[0]]
    assert await reranker.rerank("q", []) == []


@given(st.lists(st.text(min_size=1), max_size=12))
def test_fake_reranker_is_a_permutation(texts: list[str]) -> None:
    chunks = [make_chunk(text) for text in texts]
    result = asyncio.run(FakeReranker().rerank("what revenue fiscal 2024", chunks))
    assert sorted(c.chunk_id for c in result) == sorted(c.chunk_id for c in chunks)


def test_select_reranker_is_env_only() -> None:
    off = Settings(rerank_enabled=False)
    assert isinstance(select_reranker(off, None), IdentityReranker)
    fake_on = Settings(rerank_enabled=True, provider_mode="fake")
    assert isinstance(select_reranker(fake_on, None), FakeReranker)
    real_on = Settings(rerank_enabled=True, provider_mode="ollama")
    selected = select_reranker(real_on, None)
    assert isinstance(selected, OnnxReranker)
    override = IdentityReranker()
    assert select_reranker(real_on, override) is override
