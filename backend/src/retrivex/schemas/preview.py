"""Request and response shapes of the chunking preview (F-CHK-12)."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from retrivex.chunking import ChunkConfig

MAX_PREVIEW_CHARS = 200_000


class ChunkingPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(max_length=MAX_PREVIEW_CHARS)
    config: ChunkConfig = Field(default_factory=ChunkConfig)
    title: str | None = Field(default=None, max_length=255)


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
