"""Pipeline request and response schemas (F-PRJ-06, F-PIP-08).

The create and update bodies are typed, so a bad shape, an unknown node type or an invalid config
value is 422. The validate body is loose, so the same mistakes are findings in its report.
"""

import uuid
from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_core import PydanticCustomError

from retrivex.pipeline.limits import oversize_body
from retrivex.pipeline.runner import NodeStatus
from retrivex.pipeline.schema import (
    MAX_EDGES,
    MAX_NODES,
    Edge,
    Node,
    PipelineGraph,
    PipelineSettings,
    StoredModel,
    StrictModel,
    check_references,
    too_large,
)
from retrivex.schemas.pipeline_test import CitationOut

PipelineStatus = Literal["draft", "running", "completed", "failed"]
RunStatus = Literal["pending", "running", "completed", "failed", "cancelled"]
MAX_QUERY_CHARS = 2000
MAX_DESCRIPTION_CHARS = 2000

# What the validate body reads before `too_large` applies.
MAX_LOOSE_NODES = 200
MAX_LOOSE_EDGES = 400


class _GraphBody(StrictModel):
    """A request body that carries a graph or a part of one."""

    @classmethod
    def check_size(cls, data: Any) -> None:
        if isinstance(data, dict):
            too_large(oversize_body(data))


class PipelineCreate(_GraphBody):
    """An incomplete graph is accepted: work in progress can be saved. Running it is refused."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION_CHARS)
    project_id: uuid.UUID | None = None
    nodes: list[Node] = Field(max_length=MAX_NODES)
    edges: list[Edge] = Field(max_length=MAX_EDGES)
    settings: PipelineSettings = Field(default_factory=PipelineSettings)

    @model_validator(mode="after")
    def _references(self) -> Self:
        check_references(self.nodes, self.edges)
        return self

    def graph(self) -> PipelineGraph:
        return PipelineGraph(nodes=self.nodes, edges=self.edges, settings=self.settings)


class PipelineUpdate(_GraphBody):
    """Only what is sent changes. `nodes` and `edges` go together; `description` and `project_id`
    can be cleared with null, the rest cannot. `expected_version` is not a change: when it is
    given and is not the stored version, nothing is saved (409 `version_changed`)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=MAX_DESCRIPTION_CHARS)
    project_id: uuid.UUID | None = None
    nodes: list[Node] | None = Field(default=None, max_length=MAX_NODES)
    edges: list[Edge] | None = Field(default=None, max_length=MAX_EDGES)
    settings: PipelineSettings | None = None
    expected_version: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _rules(self) -> Self:
        sent = self.model_fields_set
        for name in ("name", "nodes", "edges", "settings"):
            if name in sent and getattr(self, name) is None:
                raise PydanticCustomError("null_value", f"{name} cannot be null")
        if ("nodes" in sent) != ("edges" in sent):
            raise PydanticCustomError("incomplete_graph", "nodes and edges must be sent together")
        if self.nodes is not None and self.edges is not None:
            check_references(self.nodes, self.edges)
        return self


class PipelineBaseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None
    status: PipelineStatus
    project_id: uuid.UUID | None
    preset_id: uuid.UUID | None
    version: int
    created_at: datetime
    updated_at: datetime


class PipelineOut(PipelineBaseOut, StoredModel):
    nodes: list[Node]
    edges: list[Edge]
    settings: PipelineSettings


class PipelineSummaryOut(PipelineBaseOut):
    node_count: int


class VersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    version_number: int
    created_at: datetime
    node_count: int


class GraphOut(StoredModel):
    nodes: list[Node]
    edges: list[Edge]
    settings: PipelineSettings


class VersionDetailOut(VersionOut, StoredModel):
    config: GraphOut


# -- validation and rules -------------------------------------------------------------------------


class ValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nodes: list[Any] = Field(max_length=MAX_LOOSE_NODES)
    edges: list[Any] = Field(max_length=MAX_LOOSE_EDGES)
    settings: Any = None
    project_id: uuid.UUID | None = None
    for_run: bool = False

    @model_validator(mode="before")
    @classmethod
    def _sizes(cls, data: Any) -> Any:
        if isinstance(data, dict):
            too_large(oversize_body(data))
        return data


class IssueOut(BaseModel):
    code: str
    message: str
    node_id: str | None
    edge: dict[str, str | None] | None  # {source, target}
    field: str | None


class EstimatedCostOut(BaseModel):
    """`unpriced` has null amounts, never zero."""

    status: Literal["ok", "unpriced"]
    currency: str
    ingestion: float | None
    per_query: float | None
    monthly_queries: float | None
    total: float | None
    queries_per_month: int
    doc_char_count: int
    prices_as_of: str
    prices_verified: bool
    notes: list[str]
    # The parts of `per_query` and of `ingestion`, by name; null when unpriced.
    per_query_breakdown: dict[str, float] | None
    ingestion_breakdown: dict[str, float] | None


class ValidationOut(BaseModel):
    valid: bool
    health: Literal["green", "yellow", "red"]
    errors: list[IssueOut]
    warnings: list[IssueOut]
    estimated_cost: EstimatedCostOut


class NodeTypeRuleOut(BaseModel):
    type: str
    label: str
    group: str
    min: int
    max: int | None  # null: no limit
    max_inputs: int


class EdgeRuleOut(BaseModel):
    source: str
    target: str


class LimitsOut(BaseModel):
    max_nodes: int
    max_edges: int


class RulesOut(BaseModel):
    node_types: list[NodeTypeRuleOut]
    edges: list[EdgeRuleOut]
    limits: LimitsOut


# -- runs -----------------------------------------------------------------------------------------
# Named `PipelineRun*` because `schemas.evaluate` already has `RunRequest` and `RunOut`.


class PipelineRunRequest(StrictModel):
    """`project_id` overrides the pipeline's project. A missing or blank `query` is 400
    `query_required`. When `expected_version` is given and is not the stored version, nothing is
    started (409 `version_changed`)."""

    query: str | None = Field(default=None, max_length=MAX_QUERY_CHARS)
    project_id: uuid.UUID | None = None
    expected_version: int | None = Field(default=None, ge=1)


class PipelineExecuteConfig(StrictModel):
    """A missing or blank `query` is 400 `query_required`."""

    query: str | None = Field(default=None, max_length=MAX_QUERY_CHARS)


class PipelineExecuteRequest(_GraphBody):
    """A graph that is not stored. Nodes are read as `/pipelines/validate` reads them and must
    pass validation for a run (400 `invalid_pipeline`)."""

    nodes: list[Any] = Field(max_length=MAX_LOOSE_NODES)
    edges: list[Any] = Field(max_length=MAX_LOOSE_EDGES)
    config: PipelineExecuteConfig = Field(default_factory=PipelineExecuteConfig)
    project_id: uuid.UUID | None = None


class PipelineRunAccepted(BaseModel):
    job_id: uuid.UUID
    run_id: uuid.UUID


class NodeErrorOut(BaseModel):
    code: str
    message: str


class NodeStateOut(BaseModel):
    """`skipped`: an ancestor failed (`blocked_by`) or the run ended first. `cost_usd` null means
    unknown, never free. `output` depends on the node type."""

    type: str
    status: NodeStatus
    started_at: datetime | None
    ms: int | None
    error: NodeErrorOut | None
    blocked_by: str | None
    reused: bool
    provider: str | None
    model: str | None
    cost_usd: float | None
    output: dict[str, Any] | None


class RunAnswerOut(BaseModel):
    """The answer of one generator node. `skipped`: nothing was retrieved. `partial`: a node
    upstream of it fell back (`notes` says which and how), so it did not come from the pipeline
    as configured."""

    node_id: str
    status: Literal["ok", "partial", "skipped"]
    notes: list[str] = Field(default_factory=list)
    text: str
    citations: list[CitationOut]
    provider: str | None
    model: str | None


class RunResultOut(BaseModel):
    """`total_cost_usd` is null when any part of it is unknown. It includes what earlier attempts
    of a resumed run spent, so it can exceed the sum over the nodes. `status` is `partial` when
    a node fell back, and `notes` lists how."""

    answers: list[RunAnswerOut]
    status: Literal["ok", "partial"] = "ok"
    notes: list[str] = Field(default_factory=list)
    total_cost_usd: float | None


class RunLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    created_at: datetime
    level: str
    message: str
    node_id: str | None
    node_type: str | None
    details: dict[str, Any]


class PipelineRunSummaryOut(BaseModel):
    id: uuid.UUID
    pipeline_id: uuid.UUID
    project_id: uuid.UUID | None
    job_id: uuid.UUID | None
    version: int  # the pipeline version this run uses
    mode: Literal["full", "node"]
    target_node_id: str | None
    status: RunStatus
    query: str | None
    error: str | None
    resumes: int
    total_cost_usd: float | None  # null until the run ends, and when unknown
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class PipelineRunOut(PipelineRunSummaryOut):
    node_states: dict[str, NodeStateOut]
    output: RunResultOut | None
    logs: list[RunLogOut]  # the last 100, oldest first
