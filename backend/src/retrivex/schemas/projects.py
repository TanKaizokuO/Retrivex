"""Project request and response schemas (F-PRJ-01)."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=255)
    description: str | None = None


class ProjectUpdate(BaseModel):
    """All fields optional. `status` is validated in the route so an invalid value is a 400."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    status: str | None = None


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None
    status: str
    total_files: int
    total_chunks: int
    dominant_doc_type: str | None
    created_at: datetime
    updated_at: datetime


class ProjectFileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    filename: str
    original_filename: str
    file_type: str
    file_size_bytes: int
    status: str
    is_processed: bool


class ProjectDetail(ProjectOut):
    """Project plus its files (newest first)."""

    files: list[ProjectFileOut] = Field(default_factory=list)
    corpus_config: dict[str, Any] = Field(default_factory=dict)
    analysis_result: dict[str, Any] | None = None
    content_profile: dict[str, Any] | None = None  # AI profile and `analysis_history`
