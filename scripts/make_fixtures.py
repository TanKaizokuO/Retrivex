"""Generate the small document fixtures used by the extraction tests (P06).

Run from the backend directory so the dev dependencies (reportlab, python-docx) are available:

    cd backend && uv run python ../scripts/make_fixtures.py

Output (committed) goes to backend/tests/fixtures/docs (report.pdf, guide.docx, notes.md,
code.py, faq.txt).
The output is deterministic (reportlab `invariant`, fixed core properties).
"""

from datetime import datetime
from pathlib import Path

import docx
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

OUT = Path(__file__).resolve().parents[1] / "backend" / "tests" / "fixtures" / "docs"

REPORT_P1 = (
    "Retrivex measures how retrieval strategies behave on real documents.\n"
    "This first paragraph has two visual lines so line breaks can be checked."
)
REPORT_P1B = "A second block follows after a vertical gap and must stay a separate block."
REPORT_P2 = "Page two repeats the idea: chunking quality drives retrieval quality."


def make_pdf(path: Path) -> None:
    styles = getSampleStyleSheet()
    body = ParagraphStyle("body", parent=styles["Normal"], fontSize=11, leading=14, spaceAfter=14)
    title = ParagraphStyle("title", parent=styles["Normal"], fontSize=26, leading=32, spaceAfter=14)
    story: list[object] = [Paragraph("Quarterly Retrieval Report", title)]
    story.append(Paragraph(REPORT_P1.replace("\n", "<br/>"), body))
    story.append(Paragraph(REPORT_P1B, body))
    table = Table(
        [["Metric", "Baseline", "Tuned"], ["Recall", "0.61", "0.74"], ["MRR", "0.48", "0.59"]],
        colWidths=[40 * mm, 30 * mm, 30 * mm],
    )
    table.setStyle(
        TableStyle(
            [("GRID", (0, 0), (-1, -1), 0.8, colors.black), ("FONTSIZE", (0, 0), (-1, -1), 11)]
        )
    )
    story += [Spacer(1, 6 * mm), table, PageBreak(), Paragraph(REPORT_P2, body)]
    doc = SimpleDocTemplate(
        str(path),
        pagesize=A4,
        invariant=1,
        title="Quarterly Retrieval Report",
        author="Retrivex Fixtures",
    )
    doc.build(story)


def make_docx(path: Path) -> None:
    document = docx.Document()
    document.core_properties.title = "Retrivex Guide"
    document.core_properties.author = "Retrivex Fixtures"
    document.core_properties.created = datetime(2026, 1, 1)
    document.core_properties.modified = datetime(2026, 1, 1)
    document.add_heading("Retrivex Guide", level=1)
    document.add_paragraph("Retrivex builds retrieval pipelines you can compare.")
    document.add_heading("Chunking", level=2)
    document.add_paragraph("Chunk size is measured in characters, never tokens.")
    table = document.add_table(rows=3, cols=3)
    for r, row in enumerate(
        [["Chunker", "Size", "Overlap"], ["fixed", "512", "50"], ["recursive", "512", "50"]]
    ):
        for c, value in enumerate(row):
            table.cell(r, c).text = value
    document.add_paragraph("That is the whole guide.")
    document.save(str(path))


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    make_pdf(OUT / "report.pdf")
    make_docx(OUT / "guide.docx")
    (OUT / "notes.md").write_text(
        "# Meeting notes\n\n- Decide the chunk size\n- Pick an embedder\n\n"
        "## Next steps\n\nRun the benchmark.\n",
        encoding="utf-8",
    )
    (OUT / "code.py").write_text(
        'def add(a: int, b: int) -> int:\n    """Return the sum."""\n    return a + b\n',
        encoding="utf-8",
    )
    (OUT / "faq.txt").write_text(
        "Q: What is a chunk?\nA: A slice of a document.\n\nQ: Why overlap?\nA: To keep context.\n",
        encoding="utf-8",
    )
    print(f"wrote fixtures to {OUT}")


if __name__ == "__main__":
    main()
