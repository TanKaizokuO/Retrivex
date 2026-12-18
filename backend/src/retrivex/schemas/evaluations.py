"""Evaluation-run and benchmark-run schemas (F-EVL-09, X-BEN-03).

`EvaluationConfig` is the pipeline-test config minus the question: the same retrieval and rerank
sections (camelCase and snake_case keys accepted), an optional `generation` section (absent means
retrieval only) and `judge` (needs `generation`).
"""

import uuid
from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from retrivex.bench.config import SweepSpec
from retrivex.schemas.pipeline_test import (
    PipelineGeneration,
    PipelineRerank,
    PipelineRetrieval,
    snake_keys,
)

EvaluationStatus = Literal["pending", "running", "completed", "failed"]
ResultSide = Literal["primary", "comparison"]


class EvaluationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    retrieval: PipelineRetrieval = Field(default_factory=PipelineRetrieval)
    rerank: PipelineRerank = Field(default_factory=PipelineRerank)
    generation: PipelineGeneration | None = None
    judge: bool = False

    @model_validator(mode="before")
    @classmethod
    def _normalise_keys(cls, data: object) -> object:
        return snake_keys(data)

    @model_validator(mode="after")
    def _judge_needs_generation(self) -> Self:
        if self.judge and self.generation is None:
            raise ValueError("judge needs a generation section (nothing to judge otherwise)")
        return self


class EvaluationCreate(BaseModel):
    """Run `config` (and, when given, `comparison_config` on the same items) over a dataset."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=255)
    project_id: uuid.UUID
    dataset_id: uuid.UUID
    config: EvaluationConfig = Field(default_factory=EvaluationConfig)
    comparison_config: EvaluationConfig | None = None


class EvaluationOut(BaseModel):
    """`aggregate_scores` are means over the items that have the score; `summary` counts the
    items, errors and unpriced calls. `delta` is comparison minus primary for shared scores."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str | None
    project_id: uuid.UUID
    dataset_id: uuid.UUID | None
    job_id: uuid.UUID | None
    status: EvaluationStatus
    progress: int
    config: dict[str, Any]
    comparison_config: dict[str, Any] | None
    aggregate_scores: dict[str, Any]
    comparison_scores: dict[str, Any] | None
    delta: dict[str, float] | None = None
    summary: dict[str, Any]
    total_queries: int
    completed_queries: int
    total_latency_ms: int
    total_cost_usd: float
    error: str | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime


class EvaluationResultOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    evaluation_id: uuid.UUID
    side: ResultSide
    item_id: str
    status: Literal["ok", "error"]
    error: str | None
    query: str
    expected_answer: str | None
    retrieved_chunk_ids: list[str]
    relevant_ranks: list[int]
    generated_answer: str | None
    scores: dict[str, float]
    metrics: dict[str, Any]
    providers: dict[str, Any]
    latency_ms: int
    cost_usd: float | None
    created_at: datetime


class BenchmarkCreate(BaseModel):
    """Run a sweep over the project's ready documents and the dataset's items. Without `sweep` a
    small default sweep runs (recursive 512/50, the default embedder, three retrievers, no
    reranker)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=255)
    dataset_id: uuid.UUID
    sweep: SweepSpec | None = None


class BenchmarkSummaryOut(BaseModel):
    """A benchmark row without its results document. `total_queries` / `completed_queries` count
    sweep cells."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str | None
    project_id: uuid.UUID
    dataset_id: uuid.UUID | None
    job_id: uuid.UUID | None
    status: EvaluationStatus
    progress: int
    aggregate_scores: dict[str, Any]
    summary: dict[str, Any]
    total_queries: int
    completed_queries: int
    error: str | None
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime


class BenchmarkOut(BenchmarkSummaryOut):
    """`sweep` is the spec that ran; `results` the `results.json` document (`bench.report`)."""

    sweep: dict[str, Any]
    results: dict[str, Any] | None


class BenchConfigSummary(BaseModel):
    id: str
    label: str
    status: str
    metrics: dict[str, float]
    latency_ms: dict[str, float]
    cost: dict[str, float | None]


class BenchSummaryOut(BaseModel):
    """The latest committed benchmark (`bench/results/default/results.json`) for the landing page.
    The labels are agent-curated and the providers are listed in `environment`."""

    name: str
    environment: dict[str, Any]
    cells: int
    failed_cells: int
    best: BenchConfigSummary | None
    pareto_front: list[str]
    configs: list[BenchConfigSummary]
