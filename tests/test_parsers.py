"""Seam 3: pure parsers — bytes in, page/heading-preserving block stream out.

No DB, no network: committed fixtures (one per supported type, regenerable via
scripts/make_parser_fixtures.py) plus synthetic inputs for edge cases.
"""

from pathlib import Path

import pytest

from app.parsers import ParseError, UnsupportedDocumentError, parse_document

FIXTURES = Path(__file__).parent / "fixtures" / "parsers"


def test_txt_fixture_preserves_pages_and_headings() -> None:
    blocks = parse_document((FIXTURES / "sample.txt").read_bytes(), "sample.txt")
    headings = [(b.text, b.page) for b in blocks if b.heading]
    assert headings == [
        ("Company Overview", 1),
        ("Financial Highlights", 2),
        ("Risk Factors", 3),
        ("LIQUIDITY", 3),
    ]
    body = {b.text: b.page for b in blocks if not b.heading}
    assert any("Northwind Components Inc. manufactures precision sensors" in t for t in body)
    revenue_pages = [p for t, p in body.items() if "Revenue for fiscal year 2025" in t]
    assert revenue_pages == [2]
    risk_pages = [p for t, p in body.items() if "Customer concentration remains" in t]
    assert risk_pages == [3]


def test_txt_form_feed_starts_a_new_page() -> None:
    blocks = parse_document(b"alpha\f\nbeta", "notes.txt")
    assert [(b.text, b.page) for b in blocks] == [("alpha", 1), ("beta", 2)]


def test_txt_atx_markers_are_stripped_from_heading_text() -> None:
    blocks = parse_document(b"## Financial Highlights\n\nbody text", "notes.txt")
    assert blocks[0].heading is True
    assert blocks[0].text == "Financial Highlights"


def test_txt_blank_line_separates_paragraphs() -> None:
    blocks = parse_document(b"line one\nline two\n\nnew para", "notes.txt")
    assert [b.text for b in blocks] == ["line one\nline two", "new para"]


def test_txt_caps_heading_rules() -> None:
    blocks = parse_document(
        b"KEY RISKS\n\nbody\n\nTHIS LONG ALL CAPS LINE HAS MORE THAN EIGHT WORDS IN IT\n\n"
        b"NOT A HEADING.\n\n84M USD\n\nAAPL 2025\n",
        "notes.txt",
    )
    headings = [b.text for b in blocks if b.heading]
    assert headings == ["KEY RISKS"]


def test_txt_empty_input_yields_no_blocks() -> None:
    assert parse_document(b"", "empty.txt") == []


def test_txt_invalid_utf8_is_replaced_not_fatal() -> None:
    blocks = parse_document(b"caf\xe9 latin1 byte", "notes.txt")
    assert blocks[0].text == "caf\ufffd latin1 byte"


def test_html_fixture_preserves_headings_and_order() -> None:
    blocks = parse_document((FIXTURES / "sample.html").read_bytes(), "sample.html")
    headings = [b.text for b in blocks if b.heading]
    assert headings == ["Company Overview", "Financial Highlights", "Risk Factors"]
    assert all(b.page == 1 for b in blocks)
    texts = [b.text for b in blocks]
    assert texts.index("Company Overview") < texts.index("Financial Highlights")
    assert any("Northwind Components Inc. manufactures precision sensors" in t for t in texts)
    assert any("Customer concentration remains" in t for t in texts)


def test_html_excludes_script_style_and_title() -> None:
    blocks = parse_document((FIXTURES / "sample.html").read_bytes(), "sample.html")
    joined = "\n".join(b.text for b in blocks)
    assert "must not appear" not in joined
    assert "font-family" not in joined
    assert "Sample Due Diligence Report" not in joined


def test_html_nested_block_appears_exactly_once() -> None:
    blocks = parse_document((FIXTURES / "sample.html").read_bytes(), "sample.html")
    nested = [b for b in blocks if "Nested paragraph" in b.text]
    assert len(nested) == 1
    assert nested[0].text == "Nested paragraph that must appear exactly once."


def test_html_captures_table_cells_and_list_items() -> None:
    blocks = parse_document((FIXTURES / "sample.html").read_bytes(), "sample.html")
    texts = [b.text for b in blocks]
    assert "Metric" in texts
    assert "84M USD" in texts
    assert "Customer concentration risk" in texts


def test_html_inline_markup_is_flattened_to_text() -> None:
    blocks = parse_document(
        b"<h3>Results</h3><p>Revenue grew <b>12%</b> to <i>84M</i>.</p>", "report.htm"
    )
    assert [(b.text, b.heading) for b in blocks] == [
        ("Results", True),
        ("Revenue grew 12% to 84M.", False),
    ]


def test_html_empty_input_yields_no_blocks() -> None:
    assert parse_document(b"", "empty.html") == []


def test_html_br_becomes_space_and_nested_captured_blocks_dedup() -> None:
    html = b"<blockquote><p>quoted line one<br>line two</p></blockquote><p>after</p>"
    blocks = parse_document(html, "page.html")
    assert [b.text for b in blocks] == ["quoted line one line two", "after"]


def test_html_bare_div_and_font_text_is_captured_in_order() -> None:
    # Real EDGAR 10-K HTML puts text directly in div/font without <p>.
    # Contiguous residual runs merge (one rendered text run); block elements
    # separate them.
    html = (
        b"<div>Intro line.</div><p>Paragraph one.</p><div>Middle line.</div>"
        b"<h1>Heading</h1><font>Legacy font text.</font> Trailing line."
    )
    blocks = parse_document(html, "filing.html")
    assert [b.text for b in blocks] == [
        "Intro line.",
        "Paragraph one.",
        "Middle line.",
        "Heading",
        "Legacy font text. Trailing line.",
    ]
    assert blocks[3].heading is True


def test_html_residual_text_keeps_inline_whitespace() -> None:
    blocks = parse_document(b"<div>Hello <b>world</b>!</div>", "filing.html")
    assert [b.text for b in blocks] == ["Hello world!"]


def test_html_comments_and_doctype_are_not_text() -> None:
    html = b"<!doctype html><!-- secret comment --><div>visible</div>"
    blocks = parse_document(html, "filing.html")
    assert [b.text for b in blocks] == ["visible"]


def test_docx_fixture_preserves_heading_styles_and_order() -> None:
    blocks = parse_document((FIXTURES / "sample.docx").read_bytes(), "sample.docx")
    headings = [b.text for b in blocks if b.heading]
    assert headings == ["Company Overview", "Financial Highlights", "Risk Factors"]
    assert all(b.page == 1 for b in blocks)
    texts = [b.text for b in blocks]
    assert texts.index("Company Overview") < texts.index("Financial Highlights")
    assert any("Northwind Components Inc. manufactures precision sensors" in t for t in texts)
    assert any("Customer concentration remains" in t for t in texts)


def test_docx_fixture_includes_table_text() -> None:
    blocks = parse_document((FIXTURES / "sample.docx").read_bytes(), "sample.docx")
    table_blocks = [b.text for b in blocks if "Metric" in b.text]
    assert len(table_blocks) == 1
    assert "84M USD" in table_blocks[0]


def test_docx_title_style_is_a_heading_and_blank_paragraphs_skip() -> None:
    import io

    from docx import Document

    doc = Document()
    doc.add_paragraph("Annual Report", style="Title")
    doc.add_paragraph("")
    doc.add_paragraph("Body paragraph.")
    buffer = io.BytesIO()
    doc.save(buffer)
    blocks = parse_document(buffer.getvalue(), "report.docx")
    assert [(b.text, b.heading) for b in blocks] == [
        ("Annual Report", True),
        ("Body paragraph.", False),
    ]


def test_pdf_fixture_preserves_pages_and_headings() -> None:
    blocks = parse_document((FIXTURES / "sample.pdf").read_bytes(), "sample.pdf")
    headings = [(b.text, b.page) for b in blocks if b.heading]
    assert headings == [
        ("Company Overview", 1),
        ("Financial Highlights", 2),
        ("Risk Factors", 3),
    ]
    body = [(b.text, b.page) for b in blocks if not b.heading]
    assert any(t.startswith("Northwind Components Inc.") and p == 1 for t, p in body)
    revenue = [(t, p) for t, p in body if t.startswith("Revenue for fiscal year 2025")]
    assert len(revenue) == 1
    assert revenue[0][1] == 2
    assert "Gross margin improved" in revenue[0][0]


def test_pdf_wrapped_lines_merge_into_one_paragraph_block() -> None:
    blocks = parse_document((FIXTURES / "sample.pdf").read_bytes(), "sample.pdf")
    risk = [b for b in blocks if b.text.startswith("Customer concentration remains")]
    assert len(risk) == 1
    assert risk[0].page == 3
    assert risk[0].text.endswith("3 million USD.")
    assert "\n" not in risk[0].text
    assert any(b.text.startswith("Management believes") and b.page == 3 for b in blocks)


def test_pdf_bold_caps_line_at_body_size_is_a_heading() -> None:
    from fpdf import FPDF
    from fpdf.enums import XPos, YPos

    pdf = FPDF()
    pdf.add_page()
    cell_args = {"w": 0, "h": 5, "new_x": XPos.LMARGIN, "new_y": YPos.NEXT}
    pdf.set_font("Helvetica", "", 11)
    pdf.multi_cell(text="Body sentence one.", **cell_args)
    pdf.set_font("Helvetica", "B", 11)
    pdf.multi_cell(text="KEY RISKS", **cell_args)
    pdf.set_font("Helvetica", "", 11)
    pdf.multi_cell(text="Body sentence two.", **cell_args)
    blocks = parse_document(bytes(pdf.output()), "memo.pdf")
    assert [b.text for b in blocks if b.heading] == ["KEY RISKS"]


def test_pdf_empty_page_yields_no_blocks() -> None:
    from fpdf import FPDF

    pdf = FPDF()
    pdf.add_page()
    assert parse_document(bytes(pdf.output()), "empty.pdf") == []


def test_pdf_whitespace_only_line_is_skipped() -> None:
    from fpdf import FPDF
    from fpdf.enums import XPos, YPos

    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", "", 11)
    pdf.multi_cell(0, 5, " ", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    assert parse_document(bytes(pdf.output()), "blank.pdf") == []


def test_unsupported_extension_rejected() -> None:
    with pytest.raises(UnsupportedDocumentError):
        parse_document(b"data", "malware.exe")
    with pytest.raises(UnsupportedDocumentError):
        parse_document(b"data", "noextension")


def test_extension_matching_is_case_insensitive() -> None:
    data = (FIXTURES / "sample.txt").read_bytes()
    assert parse_document(data, "SAMPLE.TXT") == parse_document(data, "sample.txt")


def test_corrupt_binary_documents_raise_parse_error() -> None:
    with pytest.raises(ParseError):
        parse_document(b"this is not a pdf", "broken.pdf")
    with pytest.raises(ParseError):
        parse_document(b"this is not a docx", "broken.docx")
