"""Pipeline-test and chunk-judge schemas (F-QRY-03, F-EVL-11, F-PRJ-05).

The pipeline-test config accepts camelCase and snake_case keys with the same meaning (`topK` and
`top_k`; `returnK` and `topN` are the rerank output count). Two spellings of one key with different
values are a 422, never a silent pick. Unknown keys are 422.
"""

import re
import uuid
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from retrivex.generation.answer import (
    DEFAULT_CONTEXT_CHUNKS,
    DEFAULT_MAX_TOKENS,
    DEFAULT_TEMPERATURE,
    MAX_CONTEXT_CHUNKS,
)
from retrivex.generation.prompts import ANSWER_PASSAGE_MAX_CHARS
from retrivex.pipeline.limits import free_form
from retrivex.pipeline.schema import too_large
from retrivex.retrieval.base import (
    DEFAULT_ALPHA,
    DEFAULT_FETCH_K,
    DEFAULT_MMR_LAMBDA,
    DEFAULT_PARENT_SIZE,
    DEFAULT_VARIANTS,
    DEFAULT_WINDOW,
    MAX_FETCH_K,
    MAX_TOP_K,
    MAX_VARIANTS,
    MAX_WINDOW,
    RRF_K,
)
from retrivex.schemas.query import (
    MAX_QUERY_CHARS,
    AugmentationOut,
    EmbeddingUsedOut,
    IndexStats,
    QueryFilters,
    QueryResultOut,
    RerankInfoOut,
    TraceOut,
)

MAX_JUDGE_CHUNKS = 20
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_RERANK_COUNT_ALIASES = {"return_k": "top_k", "top_n": "top_k"}


def snake_keys(raw: Any, aliases: dict[str, str] | None = None) -> Any:
    """`raw` with its top-level keys in snake_case (and `aliases` applied); non-dicts pass through.
    Two spellings of one key with different values raise `ValueError`."""
    if not isinstance(raw, dict):
        return raw
    out: dict[str, Any] = {}
    for key, value in raw.items():
        name = _CAMEL_RE.sub("_", key).lower() if isinstance(key, str) else key
        name = (aliases or {}).get(name, name)
        if name in out and out[name] != value:
            raise ValueError(f"'{key}' and another spelling of '{name}' have different values")
        out[name] = value
    return out


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _normalise_keys(cls, data: Any) -> Any:
        return snake_keys(data)


class PipelineRetrieval(_Section):
    """Retrieval settings (as `POST /query`). `top_k` defaults to 5, or to the larger of 20 and the
    rerank count when a reranker is set, so the reranker has candidates to choose from."""

    method: str = Field(default="hybrid", min_length=1, max_length=50)
    top_k: int | None = Field(default=None, ge=1, le=MAX_TOP_K)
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

    @model_validator(mode="before")
    @classmethod
    def _normalise_filters(cls, data: Any) -> Any:
        data = snake_keys(data)
        if isinstance(data, dict) and isinstance(data.get("filters"), dict):
            data = {**data, "filters": snake_keys(data["filters"])}
            too_large(free_form(data["filters"].get("metadata"), "filters.metadata"))
        return data


class PipelineRerank(_Section):
    """The reranker (methods and parameters as `POST /rerank`). No `method` means no reranking.
    `top_k` (also `returnK` / `topN`) is the number of chunks kept; `candidates` is how many of the
    first retrieved ones are ranked (all of them when left out)."""

    method: str | None = Field(default=None, min_length=1, max_length=40)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    parameters: dict[str, Any] = Field(default_factory=dict)
    top_k: int = Field(default=5, ge=1, le=100)
    candidates: int | None = Field(default=None, ge=1, le=MAX_TOP_K)

    @model_validator(mode="before")
    @classmethod
    def _normalise_keys(cls, data: Any) -> Any:
        data = snake_keys(data, _RERANK_COUNT_ALIASES)
        if isinstance(data, dict):
            too_large(free_form(data.get("parameters"), "parameters"))
        return data


class PipelineGeneration(_Section):
    """Answer generation. Defaults: the configured model, temperature 0.7, 512 output tokens, the
    top 5 chunks cut to 600 characters each."""

    model: str | None = Field(default=None, min_length=1, max_length=100)
    temperature: float = Field(default=DEFAULT_TEMPERATURE, ge=0.0, le=2.0)
    max_tokens: int = Field(default=DEFAULT_MAX_TOKENS, ge=1, le=4096)
    context_chunks: int = Field(default=DEFAULT_CONTEXT_CHUNKS, ge=1, le=MAX_CONTEXT_CHUNKS)
    context_chars: int = Field(default=ANSWER_PASSAGE_MAX_CHARS, ge=50, le=5000)


class PipelineConfig(_Section):
    retrieval: PipelineRetrieval = Field(default_factory=PipelineRetrieval)
    rerank: PipelineRerank = Field(default_factory=PipelineRerank)
    generation: PipelineGeneration = Field(default_factory=PipelineGeneration)
    judge: bool = True


class PipelineTestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)
    config: PipelineConfig = Field(default_factory=PipelineConfig)

    @model_validator(mode="after")
    def _query_has_text(self) -> Self:
        if not self.query.strip():
            raise ValueError("query must not be blank")
        return self


class CitationOut(BaseModel):
    index: int  # the [n] in the answer
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    filename: str


class AnswerOut(BaseModel):
    """`failed` and `skipped` carry the reason in `error`; there is never error text in `text`."""

    status: Literal["ok", "failed", "skipped"]
    text: str
    citations: list[CitationOut]
    invalid_citations: list[int]  # numbers the answer cited that are not in the context
    context_count: int
    provider: str | None
    model: str | None
    error: str | None
    notes: list[str]
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float | None
    latency_ms: float


class JudgeOut(BaseModel):
    """`judge_failed` has no scores and no verdict; `skipped` says why in `error`."""

    status: Literal["ok", "judge_failed", "skipped"]
    relevance: int | None
    faithfulness: int | None
    completeness: int | None
    verdict: Literal["good", "acceptable", "poor"] | None
    reasoning: str | None
    error: str | None
    provider: str | None
    model: str | None
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float | None


class PipelineRetrievalOut(BaseModel):
    method: str
    status: Literal["ok", "degraded"]
    notes: list[str]
    legs: list[str]
    embedding: EmbeddingUsedOut
    augmentation: AugmentationOut | None
    results: list[QueryResultOut]  # the candidates, before any reranking


class PipelineRerankOut(BaseModel):
    info: RerankInfoOut
    results: list[QueryResultOut]


class PipelineTestOut(BaseModel):
    project_id: uuid.UUID
    query: str
    status: Literal["ok", "partial"]  # partial: a step failed or degraded (see `notes`)
    notes: list[str]
    retrieval: PipelineRetrievalOut
    rerank: PipelineRerankOut | None
    context_chunk_ids: list[uuid.UUID]  # the chunks the answer was written from, in order [1..n]
    answer: AnswerOut
    judge: JudgeOut
    index: IndexStats
    trace: TraceOut
    total_cost_usd: float | None  # None when any step has no price


class ChunkJudgeRequest(BaseModel):
    """`chunk_ids` (chunks of this project) or `chunks` (`{text or content, score?}`), not both.
    Entries of `chunks` are checked by the service so that a malformed one is a 400."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)
    chunk_ids: list[uuid.UUID] | None = Field(default=None, max_length=MAX_JUDGE_CHUNKS)
    chunks: list[Any] | None = Field(default=None, max_length=MAX_JUDGE_CHUNKS)
    model: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def _query_has_text(self) -> Self:
        if not self.query.strip():
            raise ValueError("query must not be blank")
        return self


class ChunkJudgeOut(BaseModel):
    """`evaluation` is the model's JSON object as returned. `unparsed`: the reply was not JSON and
    `evaluation` is `{feedback: <raw reply>, overall_grade: "?"}`."""

    status: Literal["ok", "unparsed"]
    evaluation: dict[str, Any]
    chunk_count: int
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float | None
