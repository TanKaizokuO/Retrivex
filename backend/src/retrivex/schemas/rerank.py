"""Rerank request and response schemas (F-RRK-01)."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_DOCUMENTS = 500
MAX_QUERY_CHARS = 2000


class RerankDocument(BaseModel):
    """A candidate. `text` is checked by the service so that a missing or blank text is a 400
    (spec F-RRK-01), not a 422."""

    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(default=None, max_length=200)
    text: str | None = None
    metadata: dict[str, Any] | None = None


class RerankRequest(BaseModel):
    """Body of `POST /rerank`. `parameters` is validated per method (unknown keys, including
    `provider` and `model`, are 400); an unknown `method` is 400 `unknown_method`."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)
    documents: list[RerankDocument] = Field(max_length=MAX_DOCUMENTS)
    method: str = Field(default="bm25", min_length=1, max_length=40)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    top_k: int = Field(default=5, ge=1, le=100)
    parameters: dict[str, Any] = Field(default_factory=dict)


class RerankedDocument(BaseModel):
    index: int  # position in the request's `documents`
    id: str | None
    text: str
    metadata: dict[str, Any] | None
    rank: int
    score: float | None  # None when the document has no rerank score (see `scored`)
    scored: bool
    scores: dict[str, float]


class RerankStageOut(BaseModel):
    method: str
    keep: int
    status: Literal["ok", "partial", "degraded", "skipped"]
    implementation: str
    input_count: int
    output_count: int
    error: str | None


class RerankUsageOut(BaseModel):
    calls: int
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float | None


class RerankOut(BaseModel):
    method: str
    implementation: str  # what actually ran (flashrank -> bm25)
    status: Literal["ok", "partial", "degraded"]
    error: str | None
    score_kind: str
    provider: str
    model: str | None
    notes: list[str]
    results: list[RerankedDocument]
    stages: list[RerankStageOut]
    usage: RerankUsageOut
    latency_ms: float


class RerankMethodOut(BaseModel):
    name: str
    label: str
    description: str
    aliases: list[str]
    status: Literal["available", "unavailable", "deferred"]
    available: bool
    reason: str | None
    implementation: str
    score_kind: str
    default_model: str | None
    needs: str | None
    models: list[str]
    parameters: dict[str, Any]


class RerankMethodsOut(BaseModel):
    default_method: str
    methods: list[RerankMethodOut]
