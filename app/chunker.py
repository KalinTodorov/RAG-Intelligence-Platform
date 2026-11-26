"""Pure structure-first chunker: blocks in, citation-ready chunks out.

Sections (heading boundaries) are never crossed; within a section, text is
split by token size with a sliding overlap window. Token counts use a local
word/punctuation approximation — no tokenizer download, so the seam stays
offline and deterministic. Every chunk carries ordinal, section title,
page_start/page_end, and token_count (spec chunk metadata).
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.config import DEFAULT_CHUNK_TOKENS, DEFAULT_OVERLAP_TOKENS, validate_chunk_window
from app.parsers import Block

_TOKEN = re.compile(r"\w+|[^\w\s]")


def count_tokens(text: str) -> int:
    return sum(1 for _ in _TOKEN.finditer(text))


@dataclass(frozen=True)
class Chunk:
    ordinal: int
    text: str
    section: str
    page_start: int
    page_end: int
    token_count: int


def chunk_blocks(
    blocks: Sequence[Block],
    *,
    chunk_tokens: int = DEFAULT_CHUNK_TOKENS,
    overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
) -> list[Chunk]:
    validate_chunk_window(chunk_tokens, overlap_tokens)

    sections: list[tuple[str, list[Block]]] = [("", [])]
    for block in blocks:
        if block.heading:
            sections.append((block.text, [block]))
        else:
            sections[-1][1].append(block)

    chunks: list[Chunk] = []
    for title, section_blocks in sections:
        # Token stream with char spans into the section text, so a window's
        # text is an exact substring (original whitespace preserved).
        parts: list[str] = []
        stream: list[tuple[int, int, int]] = []
        offset = 0
        for block in section_blocks:
            if parts:
                offset += 2  # "\n\n" separator
            for match in _TOKEN.finditer(block.text):
                stream.append((offset + match.start(), offset + match.end(), block.page))
            parts.append(block.text)
            offset += len(block.text)
        if not stream:
            continue
        text = "\n\n".join(parts)

        start = 0
        total = len(stream)
        while start < total:
            end = min(start + chunk_tokens, total)
            window = stream[start:end]
            pages = [page for _, _, page in window]
            chunks.append(
                Chunk(
                    ordinal=len(chunks),
                    text=text[window[0][0] : window[-1][1]],
                    section=title,
                    page_start=min(pages),
                    page_end=max(pages),
                    token_count=end - start,
                )
            )
            if end == total:
                break
            start = end - overlap_tokens
    return chunks
