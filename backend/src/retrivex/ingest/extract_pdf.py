"""PDF extraction with pdfplumber (F-DOC-06, F-ANL-01).

Pure logic. Unlike the legacy extractor this keeps the layout: a newline between lines, a blank
line between blocks (vertical gaps and tables) and between pages. Tables are rendered as Markdown
pipe tables in reading order. Offsets in the metadata index into the returned text:

- `pages`: `[{page, start, end}]` (page numbers are 1-based)
- `headings`: `[{text, level, start}]` from font-size outliers (spec F-DOC-06 thresholds)
- `tables`: `[{page, start, end, rows, cols}]` covering the Markdown block
"""

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pdfplumber
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfminer.pdfparser import PDFSyntaxError
from pdfminer.psparser import PSException
from pdfplumber.utils.exceptions import PdfminerException

from retrivex.ingest.extraction import Extraction, ExtractionError
from retrivex.ingest.markdown import markdown_table

logger = logging.getLogger(__name__)

DEFAULT_FONT_SIZE = 12.0
HEADING_RATIO = 1.2
HEADING_MAX_CHARS = 200
FONT_SAMPLE_PAGES = 5
BLOCK_GAP_RATIO = 0.75  # a vertical gap above this fraction of the line height starts a new block
NO_TEXT_MESSAGE = "The PDF has no text layer (OCR not supported)"
ENCRYPTED_MESSAGE = "The PDF is encrypted or password-protected; remove the protection and retry"
INVALID_MESSAGE = "The file is not a readable PDF"

_INFO_KEYS = {
    "Title": "title",
    "Author": "author",
    "Subject": "subject",
    "Creator": "creator",
    "Producer": "producer",
    "CreationDate": "creation_date",
    "ModDate": "modification_date",
}


def heading_level(size: float, average: float) -> int | None:
    """Heading level from the size ratio (above 2.0 -> 1, 1.6 -> 2, 1.4 -> 3, else 4)."""
    ratio = size / average if average > 0 else 0.0
    if ratio <= HEADING_RATIO:
        return None
    if ratio > 2.0:
        return 1
    if ratio > 1.6:
        return 2
    if ratio > 1.4:
        return 3
    return 4


@dataclass
class _Item:
    top: float
    bottom: float
    kind: str  # "line" | "table"
    text: str
    size: float = 0.0
    rows: int = 0
    cols: int = 0


def _text_value(value: object) -> str | None:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if not isinstance(value, str):
        return None
    cleaned = value.replace("\x00", "").strip()
    return None if cleaned in ("", "(unspecified)") else cleaned


def _pdf_info(raw: dict[str, Any]) -> dict[str, Any]:
    info: dict[str, Any] = {}
    for key, name in _INFO_KEYS.items():
        value = _text_value(raw.get(key))
        if value is not None:
            info[name] = value
    keywords = _text_value(raw.get("Keywords"))
    if keywords is not None:
        info["keywords"] = [k.strip() for k in keywords.split(",") if k.strip()]
    return info


def _is_encrypted(pdf: pdfplumber.PDF) -> bool:
    try:
        return any("Encrypt" in xref.get_trailer() for xref in pdf.doc.xrefs)
    except (AttributeError, TypeError):
        return False


def _outside(tables: list[tuple[float, float, float, float]]) -> Any:
    def keep(obj: dict[str, Any]) -> bool:
        if obj.get("object_type") != "char":
            return True
        cx = (obj["x0"] + obj["x1"]) / 2
        cy = (obj["top"] + obj["bottom"]) / 2
        return not any(x0 <= cx <= x1 and top <= cy <= bottom for x0, top, x1, bottom in tables)

    return keep


def _page_items(page: Any) -> list[_Item]:
    """Lines and tables of one page in reading order (top to bottom)."""
    items: list[_Item] = []
    boxes: list[tuple[float, float, float, float]] = []
    try:
        for table in page.find_tables():
            markdown = markdown_table(table.extract())
            if not markdown:
                continue
            rows = table.extract()
            boxes.append(table.bbox)
            items.append(
                _Item(
                    top=table.bbox[1],
                    bottom=table.bbox[3],
                    kind="table",
                    text=markdown,
                    rows=len(rows),
                    cols=max(len(r) for r in rows),
                )
            )
    except (ValueError, TypeError, AttributeError, IndexError) as exc:
        logger.warning("table detection failed", extra={"error_type": type(exc).__name__})
        items, boxes = [], []
    source = page.filter(_outside(boxes)) if boxes else page
    for line in source.extract_text_lines(layout=False, strip=True, return_chars=True):
        text = str(line["text"]).replace("\x00", "").strip()
        if not text:
            continue
        sizes = [float(c["size"]) for c in line["chars"] if str(c.get("text", "")).strip()]
        items.append(
            _Item(
                top=float(line["top"]),
                bottom=float(line["bottom"]),
                kind="line",
                text=text,
                size=max(sizes) if sizes else 0.0,
            )
        )
    items.sort(key=lambda i: (i.top, i.bottom))
    return items


def _average_font_size(pdf: pdfplumber.PDF, pages: list[Any]) -> float:
    total, count = 0.0, 0
    for page in pages[:FONT_SAMPLE_PAGES]:
        for char in page.chars:
            if str(char.get("text", "")).strip():
                total += float(char["size"])
                count += 1
    del pdf
    return total / count if count else DEFAULT_FONT_SIZE


def extract_pdf(
    path: Path, *, page_range: tuple[int, int] | None = None, max_pages: int | None = None
) -> Extraction:
    """Extract one PDF. `page_range=(start, end)` is 1-based, start inclusive, end exclusive and
    clamped to the page count; `max_pages` (None or 0 = no limit) caps the number of pages."""
    started = time.perf_counter()
    try:
        with pdfplumber.open(path) as pdf:
            if _is_encrypted(pdf):
                raise ExtractionError(ENCRYPTED_MESSAGE)
            return _extract(pdf, started, page_range, max_pages)
    except ExtractionError:
        raise
    except (
        PdfminerException,
        PDFPasswordIncorrect,
        PDFSyntaxError,
        PSException,
        ValueError,
        TypeError,
        KeyError,
        OSError,
    ) as exc:
        inner = exc.args[0] if isinstance(exc, PdfminerException) and exc.args else exc
        # pdfminer signals encrypted files in several ways; keep the clear message for those.
        if isinstance(inner, PDFPasswordIncorrect) or "ncrypt" in str(inner):
            raise ExtractionError(ENCRYPTED_MESSAGE) from exc
        logger.warning("pdf extraction failed", extra={"error_type": type(exc).__name__})
        raise ExtractionError(INVALID_MESSAGE) from exc


def _extract(
    pdf: pdfplumber.PDF,
    started: float,
    page_range: tuple[int, int] | None,
    max_pages: int | None,
) -> Extraction:
    all_pages = list(pdf.pages)
    total_pages = len(all_pages)
    first, last = 1, total_pages + 1
    if page_range is not None:
        first = max(page_range[0], 1)
        last = min(page_range[1], total_pages + 1)
    if max_pages:
        last = min(last, first + max_pages)
    selected = all_pages[first - 1 : max(last - 1, first - 1)]
    average = _average_font_size(pdf, selected)

    parts: list[str] = []
    pos = 0
    pages_meta: list[dict[str, int]] = []
    headings: list[dict[str, Any]] = []
    tables: list[dict[str, Any]] = []
    total_blocks = 0

    def emit(text: str, separator: str) -> int:
        """Append `text` (after `separator` unless it is the very first piece); return its start."""
        nonlocal pos
        if parts:
            parts.append(separator)
            pos += len(separator)
        start = pos
        parts.append(text)
        pos += len(text)
        return start

    for number, page in enumerate(selected, start=first):
        page_start: int | None = None
        block_lines: list[str] = []
        prev: _Item | None = None
        prev_was_heading = False

        def flush_block() -> None:
            nonlocal block_lines, page_start, total_blocks
            if block_lines:
                start = emit("\n".join(block_lines), "\n\n")
                if page_start is None:
                    page_start = start
                total_blocks += 1
                block_lines = []

        for item in _page_items(page):
            if item.kind == "table":
                flush_block()
                start = emit(item.text, "\n\n")
                if page_start is None:
                    page_start = start
                total_blocks += 1
                tables.append(
                    {
                        "page": number,
                        "start": start,
                        "end": start + len(item.text),
                        "rows": item.rows,
                        "cols": item.cols,
                    }
                )
                prev, prev_was_heading = item, False
                continue
            level = (
                heading_level(item.size, average) if len(item.text) < HEADING_MAX_CHARS else None
            )
            height = max(item.bottom - item.top, 1.0)
            gap = item.top - prev.bottom if prev is not None else 0.0
            if (
                prev is None
                or prev.kind == "table"
                or prev_was_heading
                or level is not None
                or gap > BLOCK_GAP_RATIO * height
            ):
                flush_block()
            if level is not None:
                start = emit(item.text, "\n\n")
                if page_start is None:
                    page_start = start
                total_blocks += 1
                headings.append({"text": item.text, "level": level, "start": start})
            else:
                block_lines.append(item.text)
            prev, prev_was_heading = item, level is not None
        flush_block()
        if page_start is not None:
            pages_meta.append({"page": number, "start": page_start, "end": pos})

    text = "".join(parts)
    if not text.strip():
        raise ExtractionError(NO_TEXT_MESSAGE)
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    metadata: dict[str, Any] = {
        "extractor": "pdfplumber",
        "char_count": len(text),
        "page_count": total_pages,
        "pages": pages_meta,
        "headings": headings,
        "tables": tables,
        "total_blocks": total_blocks,
        "total_tables": len(tables),
        "extraction_time_ms": elapsed_ms,
        "pdf": _pdf_info(dict(pdf.metadata or {})),
    }
    return Extraction(text=text, metadata=metadata, page_count=total_pages)
