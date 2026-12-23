"""Shared extraction types and the type dispatcher (F-DOC-06, F-DOC-07, F-DOC-08, F-ANL-01).

Pure logic: no FastAPI or database imports. Extraction is synchronous and its time and memory are
unbounded for a hostile file, so the API and the worker call it through `ingest.isolated`.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# PostgreSQL text and JSONB cannot hold NUL, and a lone surrogate cannot be encoded as UTF-8.
_UNSTORABLE = re.compile(r"[\x00\ud800-\udfff]")


def sanitize_text(text: str) -> str:
    """Drop NUL and replace lone surrogates with U+FFFD."""
    return _UNSTORABLE.sub(lambda m: "" if m[0] == "\x00" else "\ufffd", text)


def _sanitize(value: Any) -> Any:
    if isinstance(value, str):
        return sanitize_text(value)
    if isinstance(value, dict):
        return {_sanitize(k): _sanitize(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_sanitize(v) for v in value]
    return value


class ExtractionError(Exception):
    """A document that cannot be turned into text; `str(exc)` is safe to show the user.

    The message never contains document content.
    """


@dataclass(frozen=True)
class Extraction:
    """Extracted plain text plus structure.

    `metadata` is merged into `documents.metadata`: `extractor` always, and for PDFs
    `pages=[{page,start,end}]`, `headings=[{text,level,start}]`, `tables`, PDF info and counters.
    """

    text: str
    metadata: dict[str, Any] = field(default_factory=dict)
    page_count: int | None = None


def extract_file(path: Path, file_type: str, original_filename: str) -> Extraction:
    """Dispatch by document type. Raises `ExtractionError` with a user-facing message.

    The text and metadata returned can always be stored (see `sanitize_text`).
    """
    extraction = _dispatch(path, file_type, original_filename)
    return Extraction(
        text=sanitize_text(extraction.text),
        metadata=_sanitize(extraction.metadata),
        page_count=extraction.page_count,
    )


def _dispatch(path: Path, file_type: str, original_filename: str) -> Extraction:
    # Imported per type: the extraction child loads only the parser it needs.
    if file_type == "pdf":
        from retrivex.ingest.extract_pdf import extract_pdf

        return extract_pdf(path)
    if file_type == "docx":
        from retrivex.ingest.extract_docx import extract_docx

        return extract_docx(path)
    if file_type == "doc":
        raise ExtractionError("Legacy .doc is not supported; save as .docx")
    from retrivex.ingest.extract_text import extract_plain

    return extract_plain(path, file_type, original_filename)
