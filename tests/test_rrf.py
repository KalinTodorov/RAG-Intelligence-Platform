"""Seam 3: reciprocal rank fusion is a pure function — unit + property tests.

RRF score = sum over legs of 1 / (k + rank), ranks 1-based. The oracle here
recomputes scores independently of the implementation.
"""

from uuid import UUID, uuid4

from hypothesis import given, settings
from hypothesis import strategies as st

from app.retrieval import rrf_fuse


def _ids(count: int) -> list[UUID]:
    return [uuid4() for _ in range(count)]


def test_fusion_scores_and_order_match_hand_computed_example() -> None:
    a, b, c, d = _ids(4)
    fused = rrf_fuse([a, b, c], [b, d], k=60)

    expected = {
        b: 1 / 62 + 1 / 61,  # rank 2 dense + rank 1 keyword
        a: 1 / 61,
        d: 1 / 62,
        c: 1 / 63,
    }
    assert [chunk_id for chunk_id, _ in fused] == [b, a, d, c]
    for chunk_id, score in fused:
        assert score == expected[chunk_id]


def test_empty_legs_fuse_to_nothing() -> None:
    assert rrf_fuse([], [], k=60) == []


def test_single_leg_keeps_its_rank_order() -> None:
    ids = _ids(5)
    fused = rrf_fuse(ids, [], k=60)
    assert [chunk_id for chunk_id, _ in fused] == ids
    assert [score for _, score in fused] == [1 / (60 + rank) for rank in range(1, 6)]


def test_chunk_in_both_legs_appears_once_with_combined_score() -> None:
    (shared,) = _ids(1)
    fused = rrf_fuse([shared], [shared], k=60)
    assert fused == [(shared, 2 / 61)]


@st.composite
def ranked_legs(draw: st.DrawFn) -> tuple[list[UUID], list[UUID], int]:
    pool = draw(st.lists(st.uuids(), min_size=0, max_size=30, unique=True))
    dense = draw(st.permutations(pool))
    keyword = draw(st.permutations(pool))
    k = draw(st.integers(min_value=1, max_value=120))
    return list(dense), list(keyword), k


@given(legs=ranked_legs())
@settings(max_examples=200, deadline=None)
def test_fusion_invariants(legs: tuple[list[UUID], list[UUID], int]) -> None:
    dense, keyword, k = legs
    fused = rrf_fuse(dense, keyword, k)
    fused_ids = [chunk_id for chunk_id, _ in fused]

    # Exactly the union of the legs, each id once.
    assert len(fused_ids) == len(set(fused_ids))
    assert set(fused_ids) == set(dense) | set(keyword)

    # Independent oracle: sum of 1/(k+rank) over both legs.
    oracle: dict[UUID, float] = {}
    for leg in (dense, keyword):
        for rank, chunk_id in enumerate(leg, start=1):
            oracle[chunk_id] = oracle.get(chunk_id, 0.0) + 1 / (k + rank)
    for chunk_id, score in fused:
        assert score == oracle[chunk_id]

    # Ranked: non-increasing scores, all positive.
    scores = [score for _, score in fused]
    assert scores == sorted(scores, reverse=True)
    assert all(score > 0 for score in scores)

    # Symmetric in the legs: swapping them changes nothing (ties break by id).
    assert rrf_fuse(keyword, dense, k) == fused
