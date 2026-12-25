"""Query request and response schemas (F-QRY-01, F-QRY-02, X-TRC-01)."""

import uuid
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from retrivex.retrieval.base import (
    DEFAULT_ALPHA,
    DEFAULT_FETCH_K,
    DEFAULT_MMR_LAMBDA,
    DEFAULT_PARENT_SIZE,
    DEFAULT_TOP_K,
    DEFAULT_VARIANTS,
    DEFAULT_WINDOW,
    MAX_FETCH_K,
    MAX_TOP_K,
    MAX_VARIANTS,
    MAX_WINDOW,
    RRF_K,
    date_bound,
)

MAX_QUERY_CHARS = 2000


class QueryFilters(BaseModel):
    """Metadata filters, applied before ranking (F-RET-09)."""

    model_config = ConfigDict(extra="forbid")

    document_ids: list[uuid.UUID] | None = Field(default=None, max_length=200)
    file_type: str | None = Field(default=None, min_length=1, max_length=20)
    metadata: dict[str, Any] | None = None
    date_after: str | None = Field(default=None, min_length=4, max_length=40)
    date_before: str | None = Field(default=None, min_length=4, max_length=40)
    min_chunk_size: int | None = Field(default=None, ge=0, le=100_000)

    @field_validator("date_after", "date_before")
    @classmethod
    def _iso_dates(cls, value: str | None) -> str | None:
        if value is not None:
            date_bound(value)
        return value


class RerankSpec(BaseModel):
    """A reranker run on the retrieved candidates; `top_k` of them are kept. Methods and their
    parameters are those of `POST /rerank` (`GET /rerank/methods`)."""

    model_config = ConfigDict(extra="forbid")

    method: str = Field(min_length=1, max_length=40)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    parameters: dict[str, Any] = Field(default_factory=dict)
    top_k: int = Field(default=DEFAULT_TOP_K, ge=1, le=100)


class QueryRequest(BaseModel):
    """Body of `POST /projects/{id}/query`. `method` is a registry key (`semantic`, `keyword`,
    `hybrid`, `mmr`, ...; `vector` is an alias of `semantic`). Unknown or unavailable methods are
    400 `strategy_unknown` / `strategy_unavailable`; nothing falls back silently."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)
    method: str = Field(default="hybrid", min_length=1, max_length=50)
    top_k: int = Field(default=DEFAULT_TOP_K, ge=1, le=MAX_TOP_K)
    alpha: float = Field(default=DEFAULT_ALPHA, ge=0.0, le=1.0)
    mmr_lambda: float = Field(default=DEFAULT_MMR_LAMBDA, ge=0.0, le=1.0)
    fetch_k: int = Field(default=DEFAULT_FETCH_K, ge=1, le=MAX_FETCH_K)
    augmentation: Literal["multi_query", "hyde", "expansion"] | None = None
    variants: int = Field(default=DEFAULT_VARIANTS, ge=1, le=MAX_VARIANTS)
    filters: QueryFilters | None = None
    embedding_model: str | None = Field(default=None, min_length=1, max_length=100)
    children: list[str] | None = Field(default=None, min_length=1, max_length=6)
    window: int = Field(default=DEFAULT_WINDOW, ge=0, le=MAX_WINDOW)
    parent_size: int = Field(default=DEFAULT_PARENT_SIZE, ge=1, le=100_000)
    rrf_k: int = Field(default=RRF_K, ge=1, le=1000)
    rerank: RerankSpec | None = None  # run after retrieval; adds a `rerank` stage to the trace

    @model_validator(mode="after")
    def _query_has_text(self) -> Self:
        if not self.query.strip():
            raise ValueError("query must not be blank")
        return self


class QueryResultOut(BaseModel):
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    filename: str
    text: str
    start_char: int
    end_char: int
    metadata: dict[str, Any]
    score: float
    scores: dict[str, float]
    rank: int
    stage: str


class EmbeddingUsedOut(BaseModel):
    model: str
    provider: str  # labels offline output: `retrivex` for the hash embedder
    dim: int


class AugmentationOut(BaseModel):
    kind: str
    status: Literal["ok", "failed"]
    queries: list[str]
    error: str | None
    source: Literal["llm", "fake"]
    provider: str | None
    model: str | None
    cached: bool
    calls: int  # LLM calls made (0 for a cache hit)
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float | None
    latency_ms: float
    metadata: dict[str, Any]


class RerankInfoOut(BaseModel):
    """What the reranker did (present only when `rerank` was requested). `results` of the
    response are the reranked chunks; `candidates` is how many it was given."""

    method: str
    implementation: str  # what actually ran (flashrank -> bm25)
    status: Literal["ok", "partial", "degraded"]
    error: str | None
    score_kind: str
    provider: str  # who computed the scores; `retrivex` for the lexical and rank methods
    model: str | None
    candidates: int
    notes: list[str]


class StageOut(BaseModel):
    name: str
    started: str
    ms: float
    provider: str | None
    model: str | None
    tokens: int
    cost_usd: float | None
    status: Literal["ok", "failed", "degraded", "skipped"]
    detail: dict[str, Any]


class TraceOut(BaseModel):
    total_ms: float
    tokens: int
    cost_usd: float | None
    stages: list[StageOut]


class QueryOut(BaseModel):
    project_id: uuid.UUID
    query: str
    method: str
    status: Literal["ok", "degraded"]
    notes: list[str]
    legs: list[str]
    embedding: EmbeddingUsedOut
    results: list[QueryResultOut]
    augmentation: AugmentationOut | None
    rerank: RerankInfoOut | None = None
    trace: TraceOut


class ScoreStats(BaseModel):
    count: int
    max: float | None
    min: float | None
    mean: float | None
    spread: float | None  # max - min
    top_gap: float | None  # top score minus the second score


class IndexStats(BaseModel):
    total_chunks: int
    embedded_chunks: int  # chunks with a vector for the embedding model used
    coverage_pct: float  # embedded / total * 100 (0 when there are no chunks)
    avg_chunk_chars: float


class QueryMetrics(BaseModel):
    embedding_ms: float
    augmentation_ms: float
    retrieval_ms: float
    total_ms: float
    scores: ScoreStats
    index: IndexStats
    comparison_hint: str


class EnrichedQueryOut(QueryOut):
    metrics: QueryMetrics
