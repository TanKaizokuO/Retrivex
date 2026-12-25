"""Evaluation-run and benchmark-run schemas (F-EVL-09, X-BEN-03).

`EvaluationConfig` is the pipeline-test config minus the question: the same retrieval and rerank
sections (camelCase and snake_case keys accepted), an optional `generation` section (absent means
retrieval only) and `judge` (needs `generation`).
"""

import json
import uuid
from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from retrivex.bench.config import SweepSpec
from retrivex.schemas.pipeline_test import (
    PipelineGeneration,
    PipelineRerank,
    PipelineRetrieval,
    snake_keys,
)

EvaluationStatus = Literal["pending", "running", "completed", "failed"]
ResultSide = Literal["primary", "comparison"]
# Limits on a sweep sent to the API; the CLI's sweep files are not held to them.
MAX_SWEEP_CELLS = 200
MAX_SWEEP_CHARS = 64 * 1024  # of the whole spec as JSON: every cell serialises its parameters
_SWEEP_AXES = ("chunkers", "embedding_models", "retrievers", "rerankers")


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
    """Run `config` (and, when given, `comparison_config` on the same items) over a dataset.

    One grader checks the claims and judges the answers of both: the server's configured language
    model, or `grader_model`. Answer relevancy is scored with the project's embedding model."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=255)
    project_id: uuid.UUID
    dataset_id: uuid.UUID
    config: EvaluationConfig = Field(default_factory=EvaluationConfig)
    comparison_config: EvaluationConfig | None = None
    grader_model: str | None = Field(default=None, min_length=1, max_length=100)

    @model_validator(mode="after")
    def _grader_has_something_to_grade(self) -> Self:
        configs = (self.config, self.comparison_config)
        if self.grader_model and all(c is None or c.generation is None for c in configs):
            raise ValueError("grader_model needs a generation section (nothing to grade)")
        return self


class EvaluationOut(BaseModel):
    """`aggregate_scores` are means over the answerable items that have the score (the
    unanswerable ones are in `summary.unanswerable_scores`); `summary` counts the items, errors and
    unpriced calls. `delta` is comparison minus primary for shared scores. `total_cost_usd` is null
    when an item's cost is unknown (`summary.priced_cost_usd` is the known part)."""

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
    total_cost_usd: float | None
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

    @field_validator("sweep", mode="before")
    @classmethod
    def _bounded_sweep(cls, data: object) -> object:
        """Refused by counting, before any element or cell is built (`SweepSpec` walks the whole
        cross product on the event loop)."""
        if not isinstance(data, dict):
            return data
        cells = 1
        for axis in _SWEEP_AXES:
            values = data.get(axis)
            if isinstance(values, list):
                cells *= max(len(values), 1)
        if cells > MAX_SWEEP_CELLS:
            raise ValueError(f"the sweep has {cells} cells; the limit is {MAX_SWEEP_CELLS}")
        if len(json.dumps(data, default=str)) > MAX_SWEEP_CHARS:
            raise ValueError(f"the sweep spec is over {MAX_SWEEP_CHARS} characters of JSON")
        return data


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
    stub_llm: bool  # the stub language model took part in ranking this cell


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
