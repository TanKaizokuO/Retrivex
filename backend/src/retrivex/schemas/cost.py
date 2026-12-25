"""Cost estimate request and response schemas (F-CST-01 .. F-CST-04)."""

from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from retrivex.chunking.base import check_overlap
from retrivex.cost.estimate import (
    DEFAULT_AVG_CHUNK_TOKENS,
    DEFAULT_CHUNK_SIZE,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_LLM_MODEL,
    DEFAULT_OVERLAP,
    DEFAULT_TOP_K,
)
from retrivex.cost.pricing import PRICES_AS_OF, PRICES_VERIFIED
from retrivex.cost.rerank import RerankSpec, UnknownTechniqueError, rerank_cost

AugmentationName = Literal["hyde", "multi_query", "expansion"]
ModelName = Field(min_length=1, max_length=200)
# Each config is priced twice and echoed back, so one request must not hold many (review A3-1).
MAX_COMPARE_CONFIGS = 20
# Far above any real corpus or chunk; without them a huge number overflows the float maths.
MAX_DOC_CHARS = 10**12
MAX_AVG_CHUNK_TOKENS = 1_000_000


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class IngestionRequest(_Request):
    doc_char_count: int = Field(ge=1, le=MAX_DOC_CHARS)
    chunk_size: int = Field(default=DEFAULT_CHUNK_SIZE, ge=64, le=8192)
    overlap: int = Field(default=DEFAULT_OVERLAP, ge=0)
    embedding_model: str = Field(default=DEFAULT_EMBEDDING_MODEL, min_length=1, max_length=200)
    contextual_chunking: bool = False
    llm_model: str = Field(default=DEFAULT_LLM_MODEL, min_length=1, max_length=200)

    @model_validator(mode="after")
    def _overlap(self) -> Self:
        check_overlap(self.chunk_size, self.overlap)
        return self


class QueryRequest(_Request):
    top_k: int = Field(default=DEFAULT_TOP_K, ge=1, le=100)
    avg_chunk_tokens: int = Field(default=DEFAULT_AVG_CHUNK_TOKENS, ge=1, le=MAX_AVG_CHUNK_TOKENS)
    embedding_model: str = Field(default=DEFAULT_EMBEDDING_MODEL, min_length=1, max_length=200)
    llm_model: str = Field(default=DEFAULT_LLM_MODEL, min_length=1, max_length=200)
    rerank: bool = False
    # The reranker's method: it is priced as that method (an offline one costs nothing), and
    # implies `rerank`. Without it `rerank` means an unnamed one at the flat rate.
    reranker: str | None = Field(default=None, min_length=1, max_length=40)
    augmentation: list[AugmentationName] = Field(default_factory=list, max_length=3)
    generate: bool = True
    queries_per_month: int | None = Field(default=None, ge=1, le=1_000_000_000)

    @field_validator("reranker")
    @classmethod
    def _priceable(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                rerank_cost(
                    RerankSpec(method=value),
                    utility_model=DEFAULT_LLM_MODEL,
                    embedding_model=DEFAULT_EMBEDDING_MODEL,
                )
            except UnknownTechniqueError as exc:
                raise ValueError(str(exc)) from None
        return value


class CompareConfig(_Request):
    chunk_size: int = Field(default=DEFAULT_CHUNK_SIZE, ge=64, le=8192)
    overlap: int = Field(default=DEFAULT_OVERLAP, ge=0)
    top_k: int = Field(default=DEFAULT_TOP_K, ge=1, le=100)
    avg_chunk_tokens: int = Field(default=DEFAULT_AVG_CHUNK_TOKENS, ge=1, le=MAX_AVG_CHUNK_TOKENS)
    embedding_model: str = Field(default=DEFAULT_EMBEDDING_MODEL, min_length=1, max_length=200)
    llm_model: str = Field(default=DEFAULT_LLM_MODEL, min_length=1, max_length=200)
    contextual_chunking: bool = False
    rerank: bool = False
    augmentation: list[AugmentationName] = Field(default_factory=list, max_length=3)
    queries_per_month: int | None = Field(default=None, ge=1, le=1_000_000_000)

    @model_validator(mode="after")
    def _overlap(self) -> Self:
        check_overlap(self.chunk_size, self.overlap)
        return self


class CompareRequest(_Request):
    doc_char_count: int = Field(ge=1, le=MAX_DOC_CHARS)
    configs: list[CompareConfig] = Field(min_length=1, max_length=MAX_COMPARE_CONFIGS)


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class IngestionOut(_Out):
    doc_char_count: int
    chunk_size: int
    overlap: int
    embedding_model: str
    contextual_chunking: bool
    llm_model: str | None
    estimated_chunks: int
    estimated_tokens: float
    embedding_cost: float
    contextual_chunking_cost: float
    total_ingestion_cost: float
    breakdown: dict[str, Any]
    prices_as_of: str = PRICES_AS_OF
    prices_verified: bool = PRICES_VERIFIED


class ProjectionOut(_Out):
    queries: int
    total_cost: float


class QueryOut(_Out):
    top_k: int
    avg_chunk_tokens: int
    embedding_model: str
    llm_model: str | None
    rerank: bool
    augmentation: list[str]
    generation_input_tokens: int | None
    per_query_cost: float
    breakdown: dict[str, float]
    monthly: list[ProjectionOut]
    prices_as_of: str = PRICES_AS_OF
    prices_verified: bool = PRICES_VERIFIED


class CompareResultOut(BaseModel):
    index: int
    config: dict[str, Any]
    ingestion: IngestionOut
    query: QueryOut
    first_month_total: float  # ingestion once + queries_per_month (default 1,000) queries


class CompareOut(BaseModel):
    results: list[CompareResultOut]
    prices_as_of: str = PRICES_AS_OF
    prices_verified: bool = PRICES_VERIFIED


class EmbeddingPriceOut(BaseModel):
    model: str
    price_per_million_tokens: float
    free: bool


class LLMPriceOut(BaseModel):
    model: str
    input_per_million_tokens: float
    output_per_million_tokens: float
    free: bool


class RerankPriceOut(BaseModel):
    price_per_query: float
    price_per_1000_searches: float
    note: str


class PricingOut(BaseModel):
    currency: str
    unit: str
    prices_as_of: str
    verified: bool
    chars_per_token: int
    embedding_models: list[EmbeddingPriceOut]
    llm_models: list[LLMPriceOut]
    rerank: RerankPriceOut
