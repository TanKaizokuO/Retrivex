"""Plain-text extraction for non-PDF, non-DOCX types (F-DOC-07).

Pure logic. Text is read as UTF-8 with replacement for undecodable bytes.
"""

import csv
import io
import json
import re
from html.parser import HTMLParser
from pathlib import Path

from retrivex.ingest.extraction import Extraction, ExtractionError

_SKIPPED_HTML_TAGS = frozenset({"script", "style", "noscript", "template", "head", "title"})
_WHITESPACE = re.compile(r"\s+")


def decode_text(data: bytes) -> str:
    """UTF-8 (BOM tolerated) with U+FFFD for invalid bytes; NUL bytes are dropped."""
    return data.decode("utf-8-sig", errors="replace").replace("\x00", "")


class _VisibleText(HTMLParser):
    """Collects each non-empty text node of the visible page on its own line."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED_HTML_TAGS:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED_HTML_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        text = _WHITESPACE.sub(" ", data).strip()
        if text:
            self.lines.append(text)


def html_to_text(source: str) -> str:
    parser = _VisibleText()
    parser.feed(source)
    parser.close()
    return "\n".join(parser.lines)


def _csv_field(value: str) -> str:
    """A field is quoted (CSV style) when it holds the `|` separator, a quote or a line break."""
    if "|" in value or '"' in value or "\n" in value or "\r" in value:
        return '"' + value.replace('"', '""') + '"'
    return value


def csv_to_text(source: str) -> str:
    """Each row as its fields joined by `|`; quoted commas stay one field."""
    try:
        rows = csv.reader(io.StringIO(source, newline=""))
        return "\n".join("|".join(_csv_field(f) for f in row) for row in rows)
    except csv.Error as exc:
        raise ExtractionError(f"Invalid CSV: {exc}") from exc


def json_to_text(source: str) -> str:
    """Parsed and re-serialised with indent 2; invalid JSON is an error (position only)."""
    try:
        value = json.loads(source)
        # Indented output uses the pure-Python encoder, which recurses further than the parser.
        return json.dumps(value, indent=2, ensure_ascii=False)
    except json.JSONDecodeError as exc:
        raise ExtractionError(f"Invalid JSON at line {exc.lineno} column {exc.colno}") from exc
    except RecursionError as exc:
        raise ExtractionError("Invalid JSON: nesting is too deep") from exc


def extract_plain(path: Path, file_type: str, original_filename: str) -> Extraction:
    """Text of one stored file. `zip` has no text (it is expanded at ingestion, F-DOC-04)."""
    if file_type == "zip":
        return Extraction(text="", metadata={"extractor": "none", "char_count": 0})
    try:
        source = decode_text(path.read_bytes())
    except OSError as exc:
        raise ExtractionError("The stored file could not be read") from exc
    if file_type == "code":
        text = f"# File: {original_filename}\n\n{source}"
    elif file_type == "csv":
        text = csv_to_text(source)
    elif file_type == "json":
        text = json_to_text(source)
    elif file_type == "html":
        text = html_to_text(source)
    else:  # txt, md, config, xml, yaml, unknown and anything else: best-effort UTF-8
        text = source
    return Extraction(text=text, metadata={"extractor": "text", "char_count": len(text)})
