"""DOCX extraction (F-DOC-07, F-ANL-01): paragraphs, heading styles and tables.

Pure logic. Heading styles become `#` levels, tables become Markdown pipe tables, and blocks are
separated by a blank line so no XML markup reaches the text.
"""

import lzma
import re
import zipfile
import zlib
from pathlib import Path
from typing import Any

import docx
from docx.document import Document as DocxDocument
from docx.opc.exceptions import PackageNotFoundError
from docx.table import Table
from docx.text.paragraph import Paragraph

from retrivex.ingest.extraction import Extraction, ExtractionError
from retrivex.ingest.markdown import markdown_table

_HEADING_STYLE = re.compile(r"^heading\s*(\d)$", re.IGNORECASE)
MAX_HEADING_LEVEL = 6


def _heading_level(paragraph: Paragraph) -> int | None:
    style = paragraph.style
    name = style.name if style is not None and style.name else ""
    if name.lower() == "title":
        return 1
    match = _HEADING_STYLE.match(name)
    if match:
        return min(max(int(match.group(1)), 1), MAX_HEADING_LEVEL)
    return None


def _table_rows(table: Table) -> list[list[str]]:
    return [[cell.text for cell in row.cells] for row in table.rows]


# A damaged package: its ZIP container, a member's compressed stream, or its XML (`SyntaxError`).
_DAMAGED = (
    PackageNotFoundError,
    zipfile.BadZipFile,
    zlib.error,
    lzma.LZMAError,
    EOFError,
    NotImplementedError,
    SyntaxError,
    KeyError,
    ValueError,
    OSError,
)


def _open(path: Path) -> DocxDocument:
    try:
        return docx.Document(str(path))
    except _DAMAGED as exc:
        raise ExtractionError("The file is not a valid DOCX document") from exc


def extract_docx(path: Path) -> Extraction:
    document = _open(path)
    parts: list[str] = []
    headings: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    pos = 0  # characters emitted so far, including the "\n\n" separators
    paragraph_count = 0
    try:
        for child in document.element.body.iterchildren():
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "p":
                paragraph = Paragraph(child, document)
                text = paragraph.text.strip().replace("\x00", "")
                if not text:
                    continue
                paragraph_count += 1
                level = _heading_level(paragraph)
                block = f"{'#' * level} {text}" if level is not None else text
                if level is not None:
                    headings.append({"text": text, "level": level, "start": pos})
            elif tag == "tbl":
                rows = _table_rows(Table(child, document))
                block = markdown_table(rows)
                if not block:
                    continue
                tables.append(
                    {
                        "start": pos,
                        "end": pos + len(block),
                        "rows": len(rows),
                        "cols": max(len(r) for r in rows),
                    }
                )
            else:
                continue
            parts.append(block)
            pos += len(block) + 2
    except (KeyError, ValueError, AttributeError) as exc:
        raise ExtractionError("The DOCX document structure could not be read") from exc
    text = "\n\n".join(parts)
    props = document.core_properties
    metadata: dict[str, Any] = {
        "extractor": "python-docx",
        "char_count": len(text),
        "paragraph_count": paragraph_count,
        "headings": headings,
        "tables": tables,
        "total_tables": len(tables),
    }
    info = {"title": props.title, "author": props.author}
    metadata["docx"] = {k: v for k, v in info.items() if v}
    return Extraction(text=text, metadata=metadata)
