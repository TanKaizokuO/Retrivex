"""Request and response schemas of the stateless evaluation endpoints (F-EVL-07, F-EVL-08)."""

from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

from retrivex.evaluation.metrics import DEFAULT_TOP_K, INFO, METRIC_NAMES
from retrivex.evaluation.schemas import MetricResult

MAX_TEXT_CHARS = 200_000
# All passages of one item together: every claim check of the item sends all of them again.
MAX_CONTEXT_CHARS = 200_000
MAX_CHUNKS = 100
MAX_BATCH_ITEMS = 50
MAX_QUALITY_CHUNKS = 200

Text = Annotated[str, Field(max_length=MAX_TEXT_CHARS)]
Label = StrictBool | StrictInt | None  # a bool, or an int that counts as true when > 0


class ContextChunk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Text = Field(min_length=1)
    relevance_label: Label = None


class EvaluateItem(BaseModel):
    """One question, its answer and the ranked retrieved chunks (rank order = list order)."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=20_000)
    answer: Text = ""
    context_chunks: list[ContextChunk] = Field(min_length=1, max_length=MAX_CHUNKS)
    ground_truth: Text | None = None


class _MetricOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metrics: list[str] | None = Field(default=None, max_length=len(METRIC_NAMES))
    top_k: int = Field(default=DEFAULT_TOP_K, ge=1, le=MAX_CHUNKS)
    model: str | None = Field(default=None, min_length=1, max_length=200)  # LLM for the claims
    embedding_model: str | None = Field(default=None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def _known_metrics(self) -> Self:
        if self.metrics is None:
            return self
        unknown = [m for m in self.metrics if m not in INFO]
        if unknown:
            raise ValueError(f"unknown metric(s) {unknown}; choose from {list(METRIC_NAMES)}")
        self.metrics = list(dict.fromkeys(self.metrics))
        return self


def _has_truth(item: EvaluateItem) -> bool:
    return item.ground_truth is not None and bool(item.ground_truth.strip())


def _check_context_size(item: EvaluateItem) -> None:
    total = sum(len(chunk.text) for chunk in item.context_chunks)
    if total > MAX_CONTEXT_CHARS:
        raise ValueError(
            f"the context_chunks of one item hold {total} characters; "
            f"at most {MAX_CONTEXT_CHARS} together"
        )


class RunRequest(EvaluateItem, _MetricOptions):
    @model_validator(mode="after")
    def _context_fits(self) -> Self:
        _check_context_size(self)
        return self

    @model_validator(mode="after")
    def _recall_needs_truth(self) -> Self:
        if self.metrics and "context_recall" in self.metrics and not _has_truth(self):
            raise ValueError("context_recall was requested but no ground_truth was given")
        return self


class BatchRequest(_MetricOptions):
    items: list[EvaluateItem] = Field(min_length=1, max_length=MAX_BATCH_ITEMS)

    @model_validator(mode="after")
    def _contexts_fit(self) -> Self:
        for item in self.items:
            _check_context_size(item)
        return self

    @model_validator(mode="after")
    def _recall_needs_truth(self) -> Self:
        if (
            self.metrics
            and "context_recall" in self.metrics
            and not any(_has_truth(i) for i in self.items)
        ):
            raise ValueError("context_recall was requested but no item has a ground_truth")
        return self


class StatusCounts(BaseModel):
    ok: int = 0
    skipped: int = 0
    error: int = 0


class ProvidersOut(BaseModel):
    llm: str | None  # provider of the claim model, None when no metric used it
    embedding: str | None


class RunOut(BaseModel):
    results: list[MetricResult]
    scores: dict[str, float]  # the ok values only, rounded to 4 decimals
    counts: StatusCounts
    providers: ProvidersOut


class BatchItemOut(BaseModel):
    index: int
    results: list[MetricResult]
    scores: dict[str, float]


class AggregateOut(BaseModel):
    """Mean over the items where the metric is ok; skipped and errored items are only counted."""

    metric: str
    mean: float | None
    counts: StatusCounts
    total: int


class BatchOut(BaseModel):
    items: list[BatchItemOut]
    aggregate: list[AggregateOut]
    counts: StatusCounts
    providers: ProvidersOut


class MetricInfoOut(BaseModel):
    name: str
    description: str
    value_range: str
    needs_labels: bool
    needs_ground_truth: bool
    needs_llm: bool
    needs_embedder: bool
    uses_top_k: bool
    default: bool


class MetricsOut(BaseModel):
    metrics: list[MetricInfoOut]
    default_top_k: int
    label_rule: str


class QualityChunk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: Text
    target_size: int = Field(default=512, ge=1, le=100_000)  # characters


class QualityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunks: list[QualityChunk] = Field(min_length=1, max_length=MAX_QUALITY_CHUNKS)
    include_coherence: bool = True
    embedding_model: str | None = Field(default=None, min_length=1, max_length=200)


class QualityItemOut(BaseModel):
    index: int
    boundary: MetricResult
    size: MetricResult
    coherence: MetricResult
    overall: float | None
    components: list[str]


class QualityAverages(BaseModel):
    overall: float | None
    boundary: float | None
    size: float | None
    coherence: float | None


class QualityOut(BaseModel):
    items: list[QualityItemOut]
    average: QualityAverages
    coherence_counts: StatusCounts
    embedding_provider: str | None
