"""Seam 3: pure chunker — structure-first, then token size with overlap.

Expected values are hand-worked from the spec's sliding-window semantics
(CHUNK_TOKENS=600, CHUNK_OVERLAP_TOKENS=80 defaults); no DB, no network.
"""

from itertools import pairwise
from pathlib import Path

import pytest

from app.chunker import DEFAULT_CHUNK_TOKENS, DEFAULT_OVERLAP_TOKENS, chunk_blocks, count_tokens
from app.parsers import Block, parse_document

FIXTURES = Path(__file__).parent / "fixtures" / "parsers"


def test_chunks_never_cross_section_boundaries() -> None:
    blocks = [
        Block("Company Overview", 1, heading=True),
        Block("alpha beta gamma", 1),
        Block("Risk Factors", 2, heading=True),
        Block("delta epsilon", 2),
    ]
    chunks = chunk_blocks(blocks)
    assert [(c.section, c.text) for c in chunks] == [
        ("Company Overview", "Company Overview\n\nalpha beta gamma"),
        ("Risk Factors", "Risk Factors\n\ndelta epsilon"),
    ]


def test_blocks_before_any_heading_have_empty_section() -> None:
    blocks = [Block("intro text", 1), Block("Title", 1, heading=True), Block("body", 1)]
    chunks = chunk_blocks(blocks)
    assert [(c.section, c.text) for c in chunks] == [
        ("", "intro text"),
        ("Title", "Title\n\nbody"),
    ]


def test_defaults_match_spec_and_overlap_ratio() -> None:
    assert DEFAULT_CHUNK_TOKENS == 600
    assert DEFAULT_OVERLAP_TOKENS == 80
    assert 0.10 <= DEFAULT_OVERLAP_TOKENS / DEFAULT_CHUNK_TOKENS <= 0.15


def test_count_tokens_counts_words_and_punctuation() -> None:
    assert count_tokens("Revenue grew 12% to 84M.") == 7
    assert count_tokens("") == 0
    assert count_tokens("   \n ") == 0


def test_long_section_splits_by_token_size_with_overlap() -> None:
    # 25 single-token words, size 10, overlap 3 -> windows [0:10] [7:17]
    # [14:24] [21:25]; the tail window ends at the section end.
    text = " ".join(f"w{i}" for i in range(25))
    chunks = chunk_blocks([Block(text, 1)], chunk_tokens=10, overlap_tokens=3)
    assert [c.token_count for c in chunks] == [10, 10, 10, 4]
    assert [c.text for c in chunks] == [
        " ".join(f"w{i}" for i in range(0, 10)),
        " ".join(f"w{i}" for i in range(7, 17)),
        " ".join(f"w{i}" for i in range(14, 24)),
        " ".join(f"w{i}" for i in range(21, 25)),
    ]


def test_consecutive_chunks_share_exactly_overlap_tokens() -> None:
    text = " ".join(f"w{i}" for i in range(25))
    chunks = chunk_blocks([Block(text, 1)], chunk_tokens=10, overlap_tokens=3)
    for prev, nxt in pairwise(chunks):
        assert prev.text.split()[-3:] == nxt.text.split()[:3]


def test_chunk_metadata_ordinal_pages_token_count() -> None:
    blocks = [
        Block("Overview", 1, heading=True),
        Block("alpha beta", 1),
        Block("gamma delta", 2),
        Block("Risk", 3, heading=True),
        Block("epsilon", 3),
    ]
    chunks = chunk_blocks(blocks, chunk_tokens=3, overlap_tokens=1)
    assert [c.ordinal for c in chunks] == [0, 1, 2]
    assert [(c.section, c.page_start, c.page_end) for c in chunks] == [
        ("Overview", 1, 1),
        ("Overview", 1, 2),
        ("Risk", 3, 3),
    ]
    assert chunks[1].text == "beta\n\ngamma delta"
    for chunk in chunks:
        assert chunk.token_count == count_tokens(chunk.text)
        assert chunk.token_count <= 3


def test_heading_counts_toward_the_first_window() -> None:
    blocks = [Block("Head", 1, heading=True), Block(" ".join(f"w{i}" for i in range(9)), 1)]
    chunks = chunk_blocks(blocks, chunk_tokens=10, overlap_tokens=3)
    assert len(chunks) == 1
    assert chunks[0].text == "Head\n\n" + " ".join(f"w{i}" for i in range(9))
    assert chunks[0].token_count == 10


def test_empty_and_whitespace_only_input_yields_no_chunks() -> None:
    assert chunk_blocks([]) == []
    assert chunk_blocks([Block("   \n ", 1)]) == []


def test_heading_only_section_yields_one_chunk() -> None:
    chunks = chunk_blocks([Block("Risk Factors", 2, heading=True)])
    assert [(c.text, c.section, c.page_start, c.page_end, c.token_count) for c in chunks] == [
        ("Risk Factors", "Risk Factors", 2, 2, 2)
    ]


def test_zero_overlap_partitions_without_repetition() -> None:
    text = " ".join(f"w{i}" for i in range(25))
    chunks = chunk_blocks([Block(text, 1)], chunk_tokens=10, overlap_tokens=0)
    assert [c.token_count for c in chunks] == [10, 10, 5]
    assert [c.text for c in chunks] == [
        " ".join(f"w{i}" for i in range(0, 10)),
        " ".join(f"w{i}" for i in range(10, 20)),
        " ".join(f"w{i}" for i in range(20, 25)),
    ]


def test_invalid_window_config_rejected() -> None:
    block = Block("x", 1)
    with pytest.raises(ValueError, match="chunk_tokens"):
        chunk_blocks([block], chunk_tokens=10, overlap_tokens=10)
    with pytest.raises(ValueError, match="chunk_tokens"):
        chunk_blocks([block], chunk_tokens=0, overlap_tokens=0)
    with pytest.raises(ValueError, match="chunk_tokens"):
        chunk_blocks([block], chunk_tokens=10, overlap_tokens=-1)


def test_parsed_fixture_chunks_carry_full_metadata() -> None:
    blocks = parse_document((FIXTURES / "sample.pdf").read_bytes(), "sample.pdf")
    chunks = chunk_blocks(blocks)
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))
    assert {c.section for c in chunks} == {
        "Company Overview",
        "Financial Highlights",
        "Risk Factors",
    }
    for chunk in chunks:
        assert chunk.text == chunk.text.strip()
        assert chunk.token_count == count_tokens(chunk.text)
        assert chunk.token_count <= DEFAULT_CHUNK_TOKENS
        assert 1 <= chunk.page_start <= chunk.page_end <= 3
    assert all(c.page_start == 3 and c.page_end == 3 for c in chunks if c.section == "Risk Factors")
