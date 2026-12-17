"""Embedding catalogue request and response schemas (F-EMB-07)."""

from pydantic import BaseModel, ConfigDict, Field


class EmbeddingModelOut(BaseModel):
    """One catalogue entry (see `providers.embeddings.catalogue.list_catalogue`)."""

    model_config = ConfigDict(extra="allow")

    id: str
    provider: str
    name: str
    dimensions: int
    quality_tier: str
    available: bool
    unavailable_reason: str | None
    price_verified: bool


class EmbeddingModelList(BaseModel):
    models: list[EmbeddingModelOut]
    total: int


class RecommendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    doc_type: str = Field(min_length=1, max_length=50)


class Recommendation(BaseModel):
    model: EmbeddingModelOut
    score: int  # number of the model's best_for tags that match the document type
    matched_tags: list[str]
    available: bool


class RecommendOut(BaseModel):
    doc_type: str
    tags: list[str]  # the tags the document type maps to (the literal string if unknown)
    known_doc_type: bool
    recommendations: list[Recommendation]
    best_available: str | None  # id of the top-ranked model that can run right now


class CompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model_ids: list[str] = Field(min_length=1, max_length=20)


class CompareOut(BaseModel):
    models: list[EmbeddingModelOut]
    total: int
