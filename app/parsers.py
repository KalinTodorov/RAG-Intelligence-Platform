"""Pure parsers: document bytes in, a page/heading-preserving block stream out.

No disk or network I/O — bytes are wrapped in memory buffers only. Pages are
1-based; types without pagination (HTML, DOCX) report page 1. Heading detection
is structural where the format carries it (HTML tags, DOCX styles) and a
documented heuristic otherwise (PDF font size/weight, TXT ATX/ALL-CAPS lines).
"""

import io
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pdfplumber
from bs4 import BeautifulSoup
from bs4.element import NavigableString, Tag
from docx import Document as DocxDocument
from docx.table import Table
from docx.text.paragraph import Paragraph

ATX_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$")
HTML_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
HTML_BLOCK_TAGS = [*HTML_HEADING_TAGS, "p", "li", "td", "th", "pre", "blockquote", "dt", "dd"]


@dataclass(frozen=True)
class Block:
    text: str
    page: int
    heading: bool = False


class ParseError(ValueError):
    """The bytes are not a readable document of the claimed type."""


class UnsupportedDocumentError(ValueError):
    """The filename extension is not one of pdf/html/htm/docx/txt."""


def parse_document(data: bytes, filename: str) -> list[Block]:
    suffix = Path(filename).suffix.lower()
    parsers = {
        ".txt": _parse_txt,
        ".html": _parse_html,
        ".htm": _parse_html,
        ".docx": _parse_docx,
        ".pdf": _parse_pdf,
    }
    parser = parsers.get(suffix)
    if parser is None:
        raise UnsupportedDocumentError(f"unsupported file type: {suffix or '(none)'}")
    try:
        return parser(data)
    except Exception as exc:
        # Untrusted bytes: pdfminer/zipfile/etc. raise a zoo of errors; the
        # worker only needs one failure type. The message carries no content.
        raise ParseError(f"cannot parse {suffix} document") from exc


def _flush(blocks: list[Block], paragraph: list[str], page: int, sep: str) -> None:
    if paragraph:
        blocks.append(Block(sep.join(paragraph), page))
        paragraph.clear()


def _is_caps_heading(line: str) -> bool:
    # Letters and spaces only: digits/punctuation would admit amount lines
    # ("84M USD"), tickers ("AAPL 2025"), and sentences as fabricated sections.
    words = line.split()
    return 0 < len(words) <= 8 and line.replace(" ", "").isalpha() and line == line.upper()


def _parse_txt(data: bytes) -> list[Block]:
    text = data.decode("utf-8", errors="replace")
    blocks: list[Block] = []
    for page, page_text in enumerate(text.split("\f"), start=1):
        paragraph: list[str] = []
        for raw_line in page_text.splitlines():
            line = raw_line.strip()
            if not line:
                _flush(blocks, paragraph, page, "\n")
            elif atx := ATX_HEADING.match(line):
                _flush(blocks, paragraph, page, "\n")
                blocks.append(Block(atx.group(1).rstrip("#").strip(), page, heading=True))
            elif _is_caps_heading(line):
                _flush(blocks, paragraph, page, "\n")
                blocks.append(Block(line, page, heading=True))
            else:
                paragraph.append(line)
        _flush(blocks, paragraph, page, "\n")
    return blocks


def _parse_html(data: bytes) -> list[Block]:
    soup = BeautifulSoup(data, "html.parser")
    for noise in soup(["head", "script", "style", "noscript", "template"]):
        noise.decompose()
    for br in soup.find_all("br"):
        br.replace_with(" ")
    blocks: list[Block] = []
    residual: list[str] = []

    def flush_residual() -> None:
        text = " ".join("".join(residual).split())
        residual.clear()
        if text:
            blocks.append(Block(text, 1))

    # Document-order walk. Captured block tags emit their whole subtree once
    # (nested p/li are never double-counted); text outside any captured block
    # — bare div/font content, routine in EDGAR filings — accumulates as
    # residual runs so no passage is silently dropped. Raw strings are kept
    # until flush so inline tags preserve source whitespace ("Hello <b>world
    # </b>!" -> "Hello world!"). Comments/doctype are NavigableString
    # subclasses, excluded by the exact-type check.
    stack = list(reversed(list(soup.children)))
    while stack:
        node = stack.pop()
        if isinstance(node, NavigableString):
            if type(node) is NavigableString:
                residual.append(str(node))
        elif isinstance(node, Tag):
            if node.name in HTML_BLOCK_TAGS:
                flush_residual()
                text = " ".join(node.get_text().split())
                if text:
                    blocks.append(Block(text, 1, heading=node.name in HTML_HEADING_TAGS))
            else:
                stack.extend(reversed(list(node.children)))
    flush_residual()
    return blocks


def _parse_docx(data: bytes) -> list[Block]:
    doc = DocxDocument(io.BytesIO(data))
    blocks: list[Block] = []
    # iter_inner_content yields paragraphs AND tables in document order;
    # .paragraphs alone would silently drop tables. DOCX pagination is a
    # render-time artifact, so every block reports page 1.
    for item in doc.iter_inner_content():
        if isinstance(item, Paragraph):
            text = item.text.strip()
            if not text:
                continue
            style = item.style.name if item.style is not None else ""
            heading = style.startswith("Heading") or style == "Title"
            blocks.append(Block(text, 1, heading=heading))
        elif isinstance(item, Table):
            rows = (" ".join(cell.text.strip() for cell in row.cells) for row in item.rows)
            text = "\n".join(row for row in rows if row.strip())
            if text:
                blocks.append(Block(text, 1))
    return blocks


@dataclass(frozen=True)
class _PdfLine:
    text: str
    size: float
    bold: bool
    top: float
    bottom: float


def _parse_pdf(data: bytes) -> list[Block]:
    # PDF carries no structure, so headings are a heuristic: a line set
    # noticeably larger than the document's body font, or bold ALL-CAPS.
    # Wrapped lines of one paragraph sit ~0.2x font-size apart; a gap above
    # 0.6x starts a new paragraph block.
    pages: list[list[_PdfLine]] = []
    size_counts: Counter[float] = Counter()
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            lines: list[_PdfLine] = []
            for raw in page.extract_text_lines():
                text = raw["text"].strip()
                if not text:
                    continue
                chars = raw["chars"]
                for char in chars:
                    size_counts[round(char["size"], 1)] += 1
                lines.append(
                    _PdfLine(
                        text=text,
                        size=max(char["size"] for char in chars),
                        bold=any("bold" in char["fontname"].lower() for char in chars),
                        top=raw["top"],
                        bottom=raw["bottom"],
                    )
                )
            pages.append(lines)
    body_size = size_counts.most_common(1)[0][0] if size_counts else 0.0

    blocks: list[Block] = []
    for page_no, lines in enumerate(pages, start=1):
        paragraph: list[str] = []
        prev_bottom: float | None = None
        for line in lines:
            heading = line.size > body_size * 1.15 or (line.bold and _is_caps_heading(line.text))
            if heading:
                _flush(blocks, paragraph, page_no, " ")
                blocks.append(Block(line.text, page_no, heading=True))
            else:
                if (
                    paragraph
                    and prev_bottom is not None
                    and line.top - prev_bottom > 0.6 * line.size
                ):
                    _flush(blocks, paragraph, page_no, " ")
                paragraph.append(line.text)
            prev_bottom = line.bottom
        _flush(blocks, paragraph, page_no, " ")
    return blocks
