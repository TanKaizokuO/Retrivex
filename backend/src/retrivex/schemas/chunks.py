"""Chunk request and response schemas (F-CHK-02, F-CHK-14, F-CHK-15). No vectors are returned."""

import uuid
from datetime import datetime
from typing import Annotated, Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from retrivex.chunking.base import ChunkConfig

FiniteFloat = Annotated[float, Field(allow_inf_nan=False)]


class ChunkRunRequest(BaseModel):
    """Body of `POST /projects/{id}/chunk`. Omitted fields fall back to the project's stored
    settings, then to the defaults (chunk 512 / overlap 50, `retrivex-hash-384`)."""

    model_config = ConfigDict(extra="forbid")

    config: ChunkConfig | None = None
    embedding_model: str | None = Field(default=None, min_length=1, max_length=100)
    force: bool = False


class ChunkStatusOut(BaseModel):
    project_id: uuid.UUID
    embedding_model: str
    total_chunks: int
    embedded_chunks: int
    is_complete: bool  # total > 0 and every chunk is embedded for `embedding_model`


class ChunkOut(BaseModel):
    """A chunk without its vectors."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: uuid.UUID
    document_id: uuid.UUID
    project_id: uuid.UUID
    filename: str
    text: str
    chunk_index: int
    token_count: int
    chunking_method: str
    chunk_size: int
    chunk_overlap: int
    start_char: int
    end_char: int
    metadata: dict[str, Any]
    created_at: datetime


class ChunkEmbeddingInfo(BaseModel):
    model_id: str
    dim: int
    provider: str


class ChunkDetail(ChunkOut):
    embed_text: str | None
    config_hash: str
    embeddings: list[ChunkEmbeddingInfo]


class SimilarRequest(BaseModel):
    """Exactly one of `text` (embedded with the model) or `vector` (its length must match)."""

    model_config = ConfigDict(extra="forbid")

    text: str | None = Field(default=None, min_length=1, max_length=20000)
    vector: list[FiniteFloat] | None = Field(default=None, min_length=1, max_length=4096)
    limit: int = Field(default=10, ge=1, le=100)
    embedding_model: str | None = Field(default=None, min_length=1, max_length=100)
    document_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _one_query(self) -> Self:
        if (self.text is None) == (self.vector is None):
            raise ValueError("Provide exactly one of 'text' or 'vector'")
        return self


class SimilarHitOut(ChunkOut):
    score: float  # 1 - cosine distance, best first


class SimilarOut(BaseModel):
    embedding_model: str
    provider: str | None  # the embedder's provider for a text query; null for a raw vector
    dim: int
    index: str  # the search that ran: "hnsw", or "exact" (small or unindexed, pg_backend)
    items: list[SimilarHitOut]
