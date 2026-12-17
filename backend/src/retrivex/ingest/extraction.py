"""Shared extraction types and the type dispatcher (F-DOC-06, F-DOC-07, F-DOC-08, F-ANL-01).

Pure logic: no FastAPI or database imports. Extraction is synchronous and CPU or IO bound; callers
run it in a worker thread (`anyio.to_thread.run_sync`).
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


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
    """Dispatch by document type. Raises `ExtractionError` with a user-facing message."""
    from retrivex.ingest.extract_docx import extract_docx
    from retrivex.ingest.extract_pdf import extract_pdf
    from retrivex.ingest.extract_text import extract_plain

    if file_type == "pdf":
        return extract_pdf(path)
    if file_type == "docx":
        return extract_docx(path)
    if file_type == "doc":
        raise ExtractionError("Legacy .doc is not supported; save as .docx")
    return extract_plain(path, file_type, original_filename)
