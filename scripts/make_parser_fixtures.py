"""Regenerate the committed parser fixtures (ticket 04), one file per type.

Usage:
    uv run python scripts/make_parser_fixtures.py [--out-dir tests/fixtures/parsers]

All four fixtures carry the same known headings, paragraphs, and (for PDF/TXT)
page breaks so parser tests can assert exact structure. The PDF uses 16/13 pt
bold headings over 11 pt body text; the TXT uses ATX and ALL-CAPS headings and
form-feed page breaks. Re-running overwrites the fixtures deterministically
(the PDF creation date is pinned).
"""

import argparse
from datetime import UTC, datetime
from pathlib import Path

from docx import Document
from fpdf import FPDF
from fpdf.enums import XPos, YPos

OVERVIEW_P1 = (
    "Northwind Components Inc. manufactures precision sensors for industrial customers. "
    "The company was founded in 2011 and employs 480 people across two facilities."
)
OVERVIEW_P2 = (
    "Revenue for fiscal year 2025 reached 84 million USD, up 12 percent year over year. "
    "Gross margin improved to 41 percent on a richer product mix."
)
FINANCE_P = (
    "Operating cash flow was 9.6 million USD. Net debt stood at 14 million USD with a "
    "leverage ratio of 1.5 times EBITDA."
)
RISK_P1 = (
    "Customer concentration remains the principal risk: the three largest customers "
    "accounted for 58 percent of fiscal 2025 revenue, and the loss of any one of them "
    "would materially reduce operating income. The company sources critical components "
    "from a single supplier in Malaysia, and any disruption at that facility could delay "
    "shipments for several months. Foreign exchange exposure is concentrated in the euro "
    "and the Malaysian ringgit; a ten percent adverse move would reduce gross profit by "
    "roughly 1.8 million USD. The company does not currently hedge this exposure. "
    "Regulatory changes in the European Union could require product redesigns before the "
    "end of fiscal 2027, and management estimates the associated engineering cost at "
    "3 million USD."
)
RISK_P2 = (
    "Management believes the current liquidity position is adequate for the next twelve months."
)

HTML = f"""<!doctype html>
<html>
<head>
<title>Sample Due Diligence Report</title>
<style>body {{ font-family: sans-serif; }}</style>
<script>var tracking = "must not appear in blocks";</script>
</head>
<body>
<h1>Company Overview</h1>
<p>{OVERVIEW_P1}</p>
<p>{OVERVIEW_P2}</p>
<h2>Financial Highlights</h2>
<p>{FINANCE_P}</p>
<div><p>Nested paragraph that must appear exactly once.</p></div>
<h1>Risk Factors</h1>
<p>{RISK_P1}</p>
<table>
<tr><th>Metric</th><th>Value</th></tr>
<tr><td>Revenue</td><td>84M USD</td></tr>
</table>
<ul>
<li>Customer concentration risk</li>
<li>Supply chain risk</li>
</ul>
<p>{RISK_P2}</p>
</body>
</html>
"""

TXT = (
    f"# Company Overview\n\n{OVERVIEW_P1}\n\f"
    f"{OVERVIEW_P2}\n\n## Financial Highlights\n\n{FINANCE_P}\n\f"
    f"# Risk Factors\n\n{RISK_P1}\n\nLIQUIDITY\n\n{RISK_P2}\n"
)


def make_pdf(path: Path) -> None:
    pdf = FPDF(format="A4")
    pdf.creation_date = datetime(2026, 1, 1, tzinfo=UTC)
    pdf.set_auto_page_break(auto=True, margin=20)

    def heading(text: str, size: int) -> None:
        pdf.set_font("Helvetica", "B", size)
        pdf.multi_cell(0, 8, text, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(2)

    def body(text: str) -> None:
        pdf.set_font("Helvetica", "", 11)
        pdf.multi_cell(0, 5, text, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(3)

    pdf.add_page()
    heading("Company Overview", 16)
    body(OVERVIEW_P1)
    pdf.add_page()
    body(OVERVIEW_P2)
    heading("Financial Highlights", 13)
    body(FINANCE_P)
    pdf.add_page()
    heading("Risk Factors", 16)
    body(RISK_P1)
    body(RISK_P2)
    pdf.output(path)


def make_docx(path: Path) -> None:
    doc = Document()
    doc.add_heading("Company Overview", level=1)
    doc.add_paragraph(OVERVIEW_P1)
    doc.add_paragraph(OVERVIEW_P2)
    doc.add_heading("Financial Highlights", level=2)
    doc.add_paragraph(FINANCE_P)
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Metric"
    table.cell(0, 1).text = "Value"
    table.cell(1, 0).text = "Revenue"
    table.cell(1, 1).text = "84M USD"
    doc.add_heading("Risk Factors", level=1)
    doc.add_paragraph(RISK_P1)
    doc.add_paragraph(RISK_P2)
    doc.save(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=Path("tests/fixtures/parsers"))
    args = parser.parse_args()
    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "sample.html").write_text(HTML, encoding="utf-8", newline="\n")
    (out_dir / "sample.txt").write_text(TXT, encoding="utf-8", newline="\n")
    make_pdf(out_dir / "sample.pdf")
    make_docx(out_dir / "sample.docx")
    print(f"Wrote sample.pdf/.html/.docx/.txt to {out_dir}")


if __name__ == "__main__":
    main()
