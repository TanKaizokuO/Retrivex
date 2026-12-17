"""Extraction of PDF, DOCX and text types.

covers: F-DOC-06, F-DOC-07, F-ANL-01
"""

from pathlib import Path

import pytest
from reportlab.lib.pdfencrypt import StandardEncryption
from reportlab.pdfgen import canvas

from retrivex.ingest.extract_docx import extract_docx
from retrivex.ingest.extract_pdf import NO_TEXT_MESSAGE, extract_pdf, heading_level
from retrivex.ingest.extract_text import (
    csv_to_text,
    decode_text,
    html_to_text,
    json_to_text,
)
from retrivex.ingest.extraction import ExtractionError, extract_file
from retrivex.ingest.markdown import markdown_table

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "docs"


# -- PDF -------------------------------------------------------------------------------------


def test_pdf_text_keeps_line_and_block_breaks() -> None:
    # covers: F-ANL-01, F-DOC-06
    result = extract_pdf(FIXTURES / "report.pdf")
    text = result.text
    assert "\n" in text
    # two visual lines of one paragraph are separated by a single newline
    assert "real documents.\nThis first paragraph" in text
    # a vertical gap starts a new block (blank line)
    assert "can be checked.\n\nA second block" in text
    assert text.splitlines()[0] == "Quarterly Retrieval Report"
    assert result.page_count == 2


def test_pdf_table_is_a_markdown_pipe_table_in_reading_order() -> None:
    # covers: F-DOC-06
    result = extract_pdf(FIXTURES / "report.pdf")
    table = "| Metric | Baseline | Tuned |\n| --- | --- | --- |\n| Recall | 0.61 | 0.74 |"
    assert table in result.text
    assert result.text.index("A second block") < result.text.index("| Metric |")
    assert result.text.index("| MRR |") < result.text.index("Page two repeats")
    # table cells are not repeated as loose text lines
    assert result.text.count("Recall") == 1
    (meta,) = result.metadata["tables"]
    assert (meta["page"], meta["rows"], meta["cols"]) == (1, 3, 3)
    assert result.text[meta["start"] : meta["end"]].startswith("| Metric")
    assert result.metadata["total_tables"] == 1


def test_pdf_page_offsets_headings_and_metadata() -> None:
    # covers: F-DOC-06, F-DOC-08
    result = extract_pdf(FIXTURES / "report.pdf")
    meta = result.metadata
    page1, page2 = meta["pages"]
    assert (page1["page"], page2["page"]) == (1, 2)
    assert result.text[page1["start"] : page1["end"]].startswith("Quarterly Retrieval Report")
    assert result.text[page2["start"] : page2["end"]].startswith("Page two repeats")
    assert page1["end"] <= page2["start"]
    (heading,) = meta["headings"]
    assert heading["text"] == "Quarterly Retrieval Report"
    assert heading["level"] == 1
    assert result.text[heading["start"] :].startswith(heading["text"])
    assert meta["pdf"]["title"] == "Quarterly Retrieval Report"
    assert meta["pdf"]["author"] == "Retrivex Fixtures"
    assert meta["page_count"] == 2
    assert meta["total_blocks"] >= 5
    assert meta["extraction_time_ms"] >= 0
    assert meta["extractor"] == "pdfplumber"


def test_pdf_page_range_is_start_inclusive_end_exclusive_and_clamped() -> None:
    # covers: F-DOC-06
    second = extract_pdf(FIXTURES / "report.pdf", page_range=(2, 3))
    assert second.text.startswith("Page two repeats")
    assert [p["page"] for p in second.metadata["pages"]] == [2]
    clamped = extract_pdf(FIXTURES / "report.pdf", page_range=(1, 99))
    assert [p["page"] for p in clamped.metadata["pages"]] == [1, 2]
    first_only = extract_pdf(FIXTURES / "report.pdf", max_pages=1)
    assert "Page two" not in first_only.text


def test_heading_level_follows_the_size_ratio() -> None:
    # covers: F-DOC-06
    assert heading_level(12.0, 12.0) is None
    assert heading_level(14.4, 12.0) is None  # exactly 1.2x is not above 1.2
    assert heading_level(15.0, 12.0) == 4
    assert heading_level(17.0, 12.0) == 3
    assert heading_level(20.0, 12.0) == 2
    assert heading_level(25.0, 12.0) == 1


def test_pdf_long_large_block_is_not_a_heading(tmp_path: Path) -> None:
    # covers: F-DOC-06
    path = tmp_path / "long.pdf"
    pdf = canvas.Canvas(str(path))
    pdf.setFont("Helvetica", 10)
    pdf.drawString(50, 780, "short body line " * 3)
    pdf.setFont("Helvetica", 24)
    long_line = "x" * 210
    pdf.drawString(5, 700, long_line)
    pdf.save()
    result = extract_pdf(path)
    assert result.metadata["headings"] == []
    assert long_line in result.text


def test_pdf_encrypted_fails_with_a_clear_message(tmp_path: Path) -> None:
    # covers: F-DOC-06
    path = tmp_path / "locked.pdf"
    pdf = canvas.Canvas(
        str(path), encrypt=StandardEncryption("user-pass", "owner-pass", canPrint=0)
    )
    pdf.drawString(72, 700, "secret text")
    pdf.save()
    with pytest.raises(ExtractionError, match="encrypted or password-protected"):
        extract_pdf(path)


def test_pdf_without_text_layer_fails(tmp_path: Path) -> None:
    # covers: F-DOC-06, F-ANL-01
    path = tmp_path / "scan.pdf"
    pdf = canvas.Canvas(str(path))
    pdf.rect(50, 50, 200, 200, fill=1)
    pdf.save()
    with pytest.raises(ExtractionError) as exc:
        extract_pdf(path)
    assert str(exc.value) == NO_TEXT_MESSAGE
    assert "no text layer (OCR not supported)" in NO_TEXT_MESSAGE


def test_pdf_garbage_fails_without_leaking_content(tmp_path: Path) -> None:
    # covers: F-DOC-08
    path = tmp_path / "bad.pdf"
    path.write_bytes(b"%PDF-1.4\nthis is not a pdf at all")
    with pytest.raises(ExtractionError, match="not a readable PDF"):
        extract_pdf(path)


# -- DOCX ------------------------------------------------------------------------------------


def test_docx_headings_paragraphs_and_tables() -> None:
    # covers: F-DOC-07, F-ANL-01
    result = extract_docx(FIXTURES / "guide.docx")
    text = result.text
    assert text.startswith("# Retrivex Guide\n\nRetrivex builds retrieval pipelines")
    assert "\n\n## Chunking\n\n" in text
    assert "| Chunker | Size | Overlap |\n| --- | --- | --- |\n| fixed | 512 | 50 |" in text
    assert "<w:" not in text
    assert [h["level"] for h in result.metadata["headings"]] == [1, 2]
    for heading in result.metadata["headings"]:
        assert text[heading["start"] :].lstrip("# ").startswith(heading["text"])
    assert result.metadata["total_tables"] == 1


def test_corrupt_docx_raises_extraction_error(tmp_path: Path) -> None:
    # covers: F-DOC-07, F-DOC-08
    path = tmp_path / "broken.docx"
    path.write_bytes(b"PK\x03\x04" + b"\x00" * 40)
    with pytest.raises(ExtractionError, match="not a valid DOCX"):
        extract_docx(path)
    not_zip = tmp_path / "plain.docx"
    not_zip.write_bytes(b"plain text pretending to be docx")
    with pytest.raises(ExtractionError):
        extract_docx(not_zip)


# -- text types ------------------------------------------------------------------------------


def test_code_starts_with_file_header_and_markdown_and_txt_are_verbatim() -> None:
    # covers: F-DOC-07
    code = extract_file(FIXTURES / "code.py", "code", "code.py")
    assert code.text.startswith("# File: code.py\n\ndef add(")
    notes = extract_file(FIXTURES / "notes.md", "md", "notes.md")
    assert notes.text == (FIXTURES / "notes.md").read_text(encoding="utf-8")
    faq = extract_file(FIXTURES / "faq.txt", "txt", "faq.txt")
    assert "Q: What is a chunk?\nA: A slice" in faq.text
    assert faq.metadata["char_count"] == len(faq.text)


def test_invalid_utf8_is_replaced() -> None:
    # covers: F-ANL-01, F-DOC-07
    assert decode_text(b"caf\xe9 ok") == "caf\ufffd ok"
    assert decode_text(b"\xef\xbb\xbfhello\x00") == "hello"


def test_csv_rows_are_pipe_joined_and_quoting_is_preserved() -> None:
    # covers: F-DOC-07
    source = 'name,comment\n"Smith, J","likes a|b"\nplain,"two\nlines"\n'
    assert csv_to_text(source) == 'name|comment\nSmith, J|"likes a|b"\nplain|"two\nlines"'


def test_json_is_reserialised_and_invalid_json_is_an_error() -> None:
    # covers: F-DOC-07
    assert json_to_text('{"a":[1,2],"b":"é"}') == '{\n  "a": [\n    1,\n    2\n  ],\n  "b": "é"\n}'
    with pytest.raises(ExtractionError) as exc:
        json_to_text('{"secret": nope}')
    assert "line 1" in str(exc.value)
    assert "secret" not in str(exc.value)


def test_html_has_visible_text_only_one_node_per_line() -> None:
    # covers: F-DOC-07
    html = (
        "<html><head><title>T</title><style>p{color:red}</style></head><body>"
        "<script>alert('x')</script><h1>Title</h1><p>First <b>bold</b> part</p>"
        "<p>Second &amp; last</p></body></html>"
    )
    assert html_to_text(html) == "Title\nFirst\nbold\npart\nSecond & last"


def test_extract_file_dispatch_rules(tmp_path: Path) -> None:
    # covers: F-DOC-07
    zipped = tmp_path / "a.zip"
    zipped.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    assert extract_file(zipped, "zip", "a.zip").text == ""
    with pytest.raises(ExtractionError, match=r"Legacy \.doc"):
        extract_file(zipped, "doc", "a.doc")
    odd = tmp_path / "data.bin"
    odd.write_bytes(b"hello \xff")
    assert extract_file(odd, "unknown", "data.bin").text == "hello \ufffd"
    bad_json = tmp_path / "x.json"
    bad_json.write_text("{nope", encoding="utf-8")
    with pytest.raises(ExtractionError):
        extract_file(bad_json, "json", "x.json")


def test_markdown_table_escapes_pipes_and_pads_rows() -> None:
    assert markdown_table([["a|b", "c"], ["d"]]) == "| a\\|b | c |\n| --- | --- |\n| d |  |"
    assert markdown_table([[None, ""], ["", None]]) == ""
    assert markdown_table([]) == ""
