"""Pipeline request and response schemas (F-PRJ-06, F-PIP-08).

The create and update bodies are typed, so a bad shape, an unknown node type or an invalid config
value is 422. The validate body is loose, so the same mistakes are findings in its report.
"""

import uuid
from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_core import PydanticCustomError

from retrivex.pipeline.schema import (
    MAX_EDGES,
    MAX_NODES,
    Edge,
    Node,
    PipelineGraph,
    PipelineSettings,
    StrictModel,
    check_references,
)

PipelineStatus = Literal["draft", "running", "completed", "failed"]

# What the validate body reads before `too_large` applies.
MAX_LOOSE_NODES = 200
MAX_LOOSE_EDGES = 400


class PipelineCreate(StrictModel):
    """An incomplete graph is accepted: work in progress can be saved. Running it is refused."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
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


class PipelineUpdate(StrictModel):
    """Only what is sent changes. `nodes` and `edges` go together; `description` and `project_id`
    can be cleared with null, the rest cannot."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    project_id: uuid.UUID | None = None
    nodes: list[Node] | None = Field(default=None, max_length=MAX_NODES)
    edges: list[Edge] | None = Field(default=None, max_length=MAX_EDGES)
    settings: PipelineSettings | None = None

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


class PipelineOut(PipelineBaseOut):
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


class GraphOut(BaseModel):
    nodes: list[Node]
    edges: list[Edge]
    settings: PipelineSettings


class VersionDetailOut(VersionOut):
    config: GraphOut


# -- validation and rules -------------------------------------------------------------------------


class ValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nodes: list[Any] = Field(max_length=MAX_LOOSE_NODES)
    edges: list[Any] = Field(max_length=MAX_LOOSE_EDGES)
    settings: Any = None
    project_id: uuid.UUID | None = None
    for_run: bool = False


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
