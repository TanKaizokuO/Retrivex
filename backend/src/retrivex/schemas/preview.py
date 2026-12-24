"""Request and response shapes of the chunking preview (F-CHK-12)."""

import uuid
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from retrivex.chunking import ChunkConfig

MAX_PREVIEW_CHARS = 200_000


class ChunkingPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str | None = Field(default=None, max_length=MAX_PREVIEW_CHARS)
    # A stored document instead of `text`: chunked with what a run has beyond the text.
    document_id: uuid.UUID | None = None
    config: ChunkConfig = Field(default_factory=ChunkConfig)
    title: str | None = Field(default=None, max_length=255)
    embedding_model: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if (self.text is None) == (self.document_id is None):
            raise ValueError("Provide exactly one of 'text' or 'document_id'")
        return self


class PreviewChunk(BaseModel):
    id: str  # "preview_<i>"
    text: str
    start: int
    end: int
    metadata: dict[str, Any]


class PreviewMetrics(BaseModel):
    count: int
    avg_size: float
    min: int
    max: int
    coverage: float  # share of non-whitespace characters that fall in some chunk


class ChunkingPreviewResponse(BaseModel):
    chunks: list[PreviewChunk]
    metrics: PreviewMetrics
    method: str
    embedding_model: str | None  # semantic: the embedder that was used
    context: dict[str, Any] | None  # contextual: provider, model, calls, failures, cost
