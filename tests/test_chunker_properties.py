"""Seam 3: hypothesis properties for the chunker's spec invariants.

For any block stream and any valid window config: contiguous ordinals, size
cap, exact overlap between consecutive same-section chunks, verbatim substring
texts, full token coverage (no source token lost), and honest page metadata.
"""

import re
from itertools import pairwise

from hypothesis import given, settings
from hypothesis import strategies as st

from app.chunker import chunk_blocks, count_tokens
from app.parsers import Block

# Deliberately independent of app.chunker's tokenizer: the property oracle
# must not share code with the implementation it checks.
_TOKEN = re.compile(r"\w+|[^\w\s]")


def tokens(text: str) -> list[str]:
    return _TOKEN.findall(text)


@st.composite
def block_streams(draw: st.DrawFn) -> list[Block]:
    blocks: list[Block] = []
    for i in range(draw(st.integers(min_value=0, max_value=12))):
        if draw(st.booleans()):
            # Unique heading texts keep section identity unambiguous.
            text = f"H{i}"
            heading = True
        else:
            words = draw(
                st.lists(
                    st.from_regex(r"[a-z]{1,6}|[.,!]", fullmatch=True), min_size=0, max_size=40
                )
            )
            text = " ".join(words)
            heading = False
        blocks.append(Block(text, draw(st.integers(min_value=1, max_value=5)), heading))
    return blocks


@st.composite
def windows(draw: st.DrawFn) -> tuple[int, int]:
    size = draw(st.integers(min_value=2, max_value=40))
    return size, draw(st.integers(min_value=0, max_value=size - 1))


def section_of(blocks: list[Block]) -> list[str]:
    """Spec rule: a heading opens a section; pre-heading blocks have none."""
    titles: list[str] = []
    current = ""
    for block in blocks:
        if block.heading:
            current = block.text
        titles.append(current)
    return titles


@given(blocks=block_streams(), window=windows())
@settings(max_examples=300, deadline=None)
def test_chunker_invariants(blocks: list[Block], window: tuple[int, int]) -> None:
    size, overlap = window
    chunks = chunk_blocks(blocks, chunk_tokens=size, overlap_tokens=overlap)

    assert [c.ordinal for c in chunks] == list(range(len(chunks)))
    titles = section_of(blocks)
    section_texts: dict[str, list[str]] = {}
    for block, title in zip(blocks, titles, strict=True):
        section_texts.setdefault(title, []).append(block.text)

    pages = [b.page for b in blocks]
    for chunk in chunks:
        assert 0 < chunk.token_count <= size
        assert chunk.token_count == count_tokens(chunk.text)
        assert chunk.text == chunk.text.strip()
        assert chunk.section in section_texts
        # Verbatim: the chunk is an exact substring of its section's text.
        assert chunk.text in "\n\n".join(section_texts[chunk.section])
        if pages:
            assert min(pages) <= chunk.page_start <= chunk.page_end <= max(pages)

    # Coverage: no source token is lost — every token of a section appears in
    # at least one of that section's chunks.
    for title, texts in section_texts.items():
        source = set(tokens("\n\n".join(texts)))
        emitted = set(tokens(" ".join(c.text for c in chunks if c.section == title)))
        assert source <= emitted

    # Exact overlap: consecutive chunks of the same section share precisely
    # the trailing `overlap` tokens of the earlier one.
    if overlap:
        for prev, nxt in pairwise(chunks):
            if prev.section == nxt.section:
                assert tokens(prev.text)[-overlap:] == tokens(nxt.text)[:overlap]
