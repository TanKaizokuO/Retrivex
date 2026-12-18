"""Generate the small document fixtures used by the extraction tests (P06).

Run from the backend directory so the dev dependencies (reportlab, python-docx) are available:

    cd backend && uv run python ../scripts/make_fixtures.py

Output (committed) goes to backend/tests/fixtures/docs (report.pdf, guide.docx, notes.md,
code.py, faq.txt) and, for the sample corpus (P16), to samples/corpus (incident_report.pdf,
onboarding_handbook.docx; the other corpus files are plain text and written by hand).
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

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "backend" / "tests" / "fixtures" / "docs"
CORPUS = ROOT / "samples" / "corpus"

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


INCIDENT_TITLE = "Incident Report IR-2026-031"
INCIDENT_PARAGRAPHS = [
    (
        "Summary",
        "On 21 September 2026 the Acme Vector Store hosted service was slow for 47 minutes. "
        "Search requests took more than 2 seconds instead of the usual 40 milliseconds. "
        "No data was lost and no customer data was exposed.",
    ),
    (
        "Cause",
        "A scheduled compaction of the largest shared cluster started during the daily traffic "
        "peak. The compaction job ran with the old setting that allowed it to use 8 worker "
        "threads, and it took the disk bandwidth that search needed. The setting should have "
        "been lowered to 2 threads after release 2.3.0 but the change was missed.",
    ),
    (
        "Resolution",
        "The on-call engineer paused the compaction at 14:12 UTC and latency returned to normal "
        "at 14:19 UTC. The compaction was finished the next night at 03:00 with 2 worker threads.",
    ),
]
INCIDENT_TABLE = [
    ["Time (UTC)", "Event", "Owner"],
    ["13:32", "Latency alert fires for cluster eu-2", "Monitoring"],
    ["13:41", "On-call engineer acknowledges the alert", "J. Okafor"],
    ["14:12", "Compaction job paused", "J. Okafor"],
    ["14:19", "Latency back to 40 ms", "Monitoring"],
]
INCIDENT_ACTIONS = (
    "Actions: the compaction thread limit is now stored in the cluster template, "
    "an alert fires when compaction runs between 12:00 and 16:00 UTC, "
    "and the runbook was updated on 28 September 2026."
)


def make_incident_pdf(path: Path) -> None:
    styles = getSampleStyleSheet()
    body = ParagraphStyle("body", parent=styles["Normal"], fontSize=11, leading=14, spaceAfter=10)
    head = ParagraphStyle("head", parent=styles["Normal"], fontSize=15, leading=18, spaceAfter=8)
    title = ParagraphStyle("title", parent=styles["Normal"], fontSize=24, leading=30, spaceAfter=14)
    story: list[object] = [Paragraph(INCIDENT_TITLE, title)]
    for heading, text in INCIDENT_PARAGRAPHS:
        story += [Paragraph(heading, head), Paragraph(text, body)]
    story.append(Paragraph("Timeline", head))
    table = Table(INCIDENT_TABLE, colWidths=[30 * mm, 80 * mm, 30 * mm])
    table.setStyle(
        TableStyle(
            [("GRID", (0, 0), (-1, -1), 0.8, colors.black), ("FONTSIZE", (0, 0), (-1, -1), 10)]
        )
    )
    story += [table, Spacer(1, 6 * mm), Paragraph(INCIDENT_ACTIONS, body)]
    SimpleDocTemplate(
        str(path),
        pagesize=A4,
        invariant=1,
        title=INCIDENT_TITLE,
        author="Retrivex Samples",
    ).build(story)


HANDBOOK = [
    (
        "Welcome",
        [
            "Welcome to Acme Corporation. This handbook explains what happens in your first "
            "weeks and where to find help. Read it together with your manager on your first day.",
        ],
    ),
    (
        "Your first week",
        [
            "On your first day you receive a laptop, a badge and an account for the company "
            "directory. Your manager meets you at 9:30 and walks you through the team.",
            "By the end of the first week you must complete the security training. The training "
            "takes about 90 minutes and the certificate is valid for 12 months.",
        ],
    ),
    (
        "Working hours and leave",
        [
            "Core hours are 10:00 to 15:00, when everyone is expected to be available. Outside "
            "core hours you may arrange your day with your manager.",
            "Every employee has 25 days of paid annual leave per year, plus public holidays. "
            "Leave that is not used can be carried over until 31 March of the next year, up to "
            "5 days.",
            "If you are ill, tell your manager before 10:00 on the first day. A medical note is "
            "needed after 3 days of absence in a row.",
        ],
    ),
    (
        "Equipment and expenses",
        [
            "Company laptops must use full-disk encryption and must be locked when you leave "
            "them. Report a lost or stolen device to the IT desk within 2 hours.",
            "Submit expense claims within 30 days of the purchase through the finance portal. "
            "Claims over 500 euros need approval from your manager before you buy.",
        ],
    ),
]
HANDBOOK_TABLE = [
    ["Role", "Contact", "Response time"],
    ["IT desk", "it@acme.example", "4 hours"],
    ["People team", "people@acme.example", "1 business day"],
    ["Finance", "finance@acme.example", "2 business days"],
]


def make_handbook_docx(path: Path) -> None:
    document = docx.Document()
    document.core_properties.title = "Acme Onboarding Handbook"
    document.core_properties.author = "Retrivex Samples"
    document.core_properties.created = datetime(2026, 1, 1)
    document.core_properties.modified = datetime(2026, 1, 1)
    document.add_heading("Acme Onboarding Handbook", level=1)
    for heading, paragraphs in HANDBOOK:
        document.add_heading(heading, level=2)
        for paragraph in paragraphs:
            document.add_paragraph(paragraph)
    document.add_heading("Who to contact", level=2)
    table = document.add_table(rows=len(HANDBOOK_TABLE), cols=3)
    for r, row in enumerate(HANDBOOK_TABLE):
        for c, value in enumerate(row):
            table.cell(r, c).text = value
    document.add_paragraph("Welcome aboard.")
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
    CORPUS.mkdir(parents=True, exist_ok=True)
    make_incident_pdf(CORPUS / "incident_report.pdf")
    make_handbook_docx(CORPUS / "onboarding_handbook.docx")
    print(f"wrote fixtures to {OUT} and the sample corpus PDF/DOCX to {CORPUS}")


if __name__ == "__main__":
    main()
