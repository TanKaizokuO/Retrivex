"""Document response schemas. `file_path` is deliberately absent (spec 8.0: no server paths)."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class DocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: uuid.UUID
    project_id: uuid.UUID | None
    filename: str
    original_filename: str
    file_type: str
    file_size_bytes: int
    sha256: str | None
    page_count: int | None
    status: str
    error: str | None
    is_processed: bool
    metadata: dict[str, Any] = Field(validation_alias="doc_metadata")
    chunk_count: int = 0
    created_at: datetime
    updated_at: datetime


class DocumentDetail(DocumentOut):
    """The document plus its full extracted text (null until processed)."""

    extracted_text: str | None


class IngestIssue(BaseModel):
    """A file or ZIP member that was not ingested. `reason` is a stable code, `message` is text."""

    filename: str
    reason: str
    message: str


class IngestOut(BaseModel):
    """Result of a ZIP or folder upload (F-DOC-04/05)."""

    documents: list[DocumentOut]
    failed: list[IngestIssue]
    skipped: list[IngestIssue]
