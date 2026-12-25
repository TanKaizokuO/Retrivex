"""The stored shape of a pipeline graph: 7 node types, their configs, edges and settings.

Every config may be `{}`: the defaults are filled in and returned. Every id in a config is a
registry id; whether it can run here is `pipeline.validate`'s question, not this module's. Only a
technique list's `primary` runs; the other rows are saved alternatives.

A rule broken here raises the pydantic error type `INVALID` with a `field` in its context and a
message that never contains a config value.

Pure: no FastAPI or database imports. Must not import `recommend.vocabulary` (it imports this).
"""

import math
import re
import uuid
from collections import Counter
from collections.abc import Sequence
from contextvars import ContextVar
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from retrivex.chunking.base import (
    DEFAULT_CHUNK_SIZE,
    DEFAULT_METHOD,
    DEFAULT_OVERLAP,
    MAX_CHUNK_SIZE,
    MIN_CHUNK_SIZE,
    ChunkConfig,
    check_overlap,
)
from retrivex.generation.answer import (
    DEFAULT_CONTEXT_CHUNKS,
    DEFAULT_MAX_TOKENS,
    DEFAULT_TEMPERATURE,
    MAX_CONTEXT_CHUNKS,
)
from retrivex.generation.prompts import ANSWER_PASSAGE_MAX_CHARS
from retrivex.pipeline.limits import Oversize
from retrivex.retrieval.base import (
    DEFAULT_ALPHA,
    DEFAULT_FETCH_K,
    DEFAULT_MMR_LAMBDA,
    DEFAULT_PARENT_SIZE,
    DEFAULT_TOP_K,
    DEFAULT_VARIANTS,
    DEFAULT_WINDOW,
    MAX_FETCH_K,
    MAX_VARIANTS,
    MAX_WINDOW,
    RRF_K,
    date_bound,
)

MAX_NODES = 30
MAX_EDGES = 60
MAX_TECHNIQUES = 20
MAX_DOCUMENT_IDS = 200
MAX_RETRIEVAL_TOP_K = 50
MAX_CANDIDATES = 50
MAX_PARENT_SIZE = 8000
MAX_DEPTH = 64  # of free-form values; pydantic cannot serialise past about 250
DEFAULT_RETRIEVER = "hybrid"
DEFAULT_RERANKER = "bm25"
DEFAULT_CANDIDATES = 20
NODE_ID_PATTERN = r"^[A-Za-z0-9_.:-]{1,64}$"

INVALID = "invalid_config"
UNSTORABLE = "unstorable"
TOO_LARGE = "too_large"
DUPLICATE_NODE_ID = "duplicate_node_id"
UNKNOWN_EDGE_ENDPOINT = "unknown_edge_endpoint"

# The vocabulary's "No reranker" choice (`vocabulary.NONE_RERANKER`, not importable from here).
_NO_RERANKER = "none"
# PostgreSQL JSONB cannot hold NUL, and a lone surrogate cannot be encoded as UTF-8.
_UNSTORABLE_TEXT = re.compile(r"[\x00\ud800-\udfff]")

NodeId = Annotated[str, Field(pattern=NODE_ID_PATTERN)]
TechniqueId = Annotated[str, Field(min_length=1, max_length=64)]
ModelId = Annotated[str, Field(min_length=1, max_length=200)]


def _invalid(field: str, message: str) -> PydanticCustomError:
    return PydanticCustomError(INVALID, message, {"field": field})


def _unstorable_path(data: Any) -> tuple[str, ...] | None:
    """Where the first value that cannot be stored is (a string or number JSONB refuses, or
    nesting past `MAX_DEPTH`), or None; only the first two parts of the path. Not recursive: the
    input may be nested as deeply as the JSON parser allows."""
    stack: list[tuple[Any, tuple[str, ...], int]] = [(data, (), 0)]
    while stack:
        item, path, depth = stack.pop()
        if depth > MAX_DEPTH:
            return path
        if isinstance(item, str):
            if _UNSTORABLE_TEXT.search(item):
                return path
        elif isinstance(item, float):
            if not math.isfinite(item):
                return path
        elif isinstance(item, dict):
            for key, value in item.items():
                if isinstance(key, str) and _UNSTORABLE_TEXT.search(key):
                    return path
                below = (*path, str(key)) if depth < 2 else path
                stack.append((value, below, depth + 1))
        elif isinstance(item, list | tuple):
            for index, value in enumerate(item):
                below = (*path, str(index)) if depth < 2 else path
                stack.append((value, below, depth + 1))
    return None


# Set while a value that was already scanned, or that needs no scan, is being validated: the
# models inside it then do not walk their part of it again.
_CHECKED: ContextVar[bool] = ContextVar("retrivex_graph_checked", default=False)
# Set while stored data is read for a response: rules newer than the data are not applied to it.
_STORED: ContextVar[bool] = ContextVar("retrivex_graph_stored", default=False)


def too_large(found: Oversize | None) -> None:
    """A pydantic error for `found`, which names the field and the limit."""
    if found is not None:
        raise PydanticCustomError(
            TOO_LARGE, found.message, {"field": found.field, "limit": found.limit}
        )


class StrictModel(BaseModel):
    """No unknown fields, and nothing the database cannot store. The outermost model of a value
    checks all of it once."""

    model_config = ConfigDict(extra="forbid")

    @classmethod
    def check_size(cls, data: Any) -> None:
        """The size caps of a request body, before anything walks it."""

    @model_validator(mode="wrap")
    @classmethod
    def _storable(cls, data: Any, handler: ModelWrapValidatorHandler[Self]) -> Self:
        if _CHECKED.get():
            return handler(data)
        cls.check_size(data)
        path = _unstorable_path(data)
        if path is not None:
            raise PydanticCustomError(
                UNSTORABLE,
                "NUL characters, lone surrogates, non-finite numbers and very deep nesting "
                "cannot be stored",
                {"field": ".".join(path)},
            )
        token = _CHECKED.set(True)
        try:
            return handler(data)
        finally:
            _CHECKED.reset(token)


class StoredModel(BaseModel):
    """A response made from stored data. It was checked when it was written, and a graph above
    today's limits, or with a date from before dates had to be ISO, stays readable."""

    @model_validator(mode="wrap")
    @classmethod
    def _trusted(cls, data: Any, handler: ModelWrapValidatorHandler[Self]) -> Self:
        checked, stored = _CHECKED.set(True), _STORED.set(True)
        try:
            return handler(data)
        finally:
            _STORED.reset(stored)
            _CHECKED.reset(checked)


# --- node configs ------------------------------------------------------------------------------


class SourceConfig(StrictModel):
    """`project`: every ready document of the run's project. `documents`: the listed ones."""

    mode: Literal["project", "documents"] = "project"
    document_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_DOCUMENT_IDS)

    @model_validator(mode="after")
    def _ids_match_mode(self) -> Self:
        if self.mode == "documents" and not self.document_ids:
            raise _invalid("document_ids", "mode 'documents' needs at least one document id")
        if self.mode == "project" and self.document_ids:
            raise _invalid("document_ids", "document_ids must be empty when mode is 'project'")
        return self


class TechniqueRow(StrictModel):
    id: TechniqueId
    enabled: bool = True
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    reasoning: str = Field(default="", max_length=2000)


class _TechniqueConfig(StrictModel):
    """A technique list: only `primary` runs. Subclasses declare the default primary."""

    primary: TechniqueId
    techniques: list[TechniqueRow] = Field(default_factory=list, max_length=MAX_TECHNIQUES)

    @model_validator(mode="after")
    def _primary_is_listed(self) -> Self:
        if not self.techniques:
            self.techniques = [TechniqueRow(id=self.primary)]
        ids = [row.id for row in self.techniques]
        if len(ids) != len(set(ids)):
            raise _invalid("techniques", "technique ids must be unique")
        row = next((r for r in self.techniques if r.id == self.primary), None)
        if row is None:
            raise _invalid("primary", "primary must be one of the listed techniques")
        if not row.enabled:
            raise _invalid("primary", "the primary technique must be enabled")
        return self


class ChunkerConfig(_TechniqueConfig):
    """`primary` is the chunking method; the other fields are `ChunkConfig`'s, in characters, and
    follow its rules (overlap at most half of `chunk_size`, checked against the default overlap)."""

    primary: TechniqueId = DEFAULT_METHOD
    chunk_size: int = Field(default=DEFAULT_CHUNK_SIZE, ge=MIN_CHUNK_SIZE, le=MAX_CHUNK_SIZE)
    overlap: int = Field(default=DEFAULT_OVERLAP, ge=0)
    min_chunk_size: int = Field(default=100, ge=10)
    threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    threshold_percentile: int = Field(default=90, ge=0, le=100)
    window_size: int = Field(default=0, ge=0, le=1000)
    window_overlap: int = Field(default=0, ge=0, le=1000)
    base_method: TechniqueId = DEFAULT_METHOD

    @model_validator(mode="after")
    def _chunk_rules(self) -> Self:
        try:
            check_overlap(self.chunk_size, self.overlap)
        except ValueError:
            raise _invalid("overlap", "overlap must be at most half of chunk_size") from None
        try:
            self.to_chunk_config()
        except ValidationError:  # the other cross-field rule of `ChunkConfig`
            raise _invalid(
                "window_overlap", "window_overlap must be at most half of the window"
            ) from None
        return self

    def to_chunk_config(self) -> ChunkConfig:
        return ChunkConfig(
            method=self.primary,
            chunk_size=self.chunk_size,
            overlap=self.overlap,
            min_chunk_size=self.min_chunk_size,
            threshold=self.threshold,
            threshold_percentile=self.threshold_percentile,
            window_size=self.window_size,
            window_overlap=self.window_overlap,
            base_method=self.base_method,
        )


class EmbedderConfig(StrictModel):
    model: ModelId | None = None  # None: the server's `default_embedding_model`


class VectorStoreConfig(StrictModel):
    provider: Literal["pgvector"] = "pgvector"
    distance: Literal["cosine"] = "cosine"


class FiltersConfig(StrictModel):
    """`QueryFilters` without `document_ids`: documents are chosen on the source node."""

    file_type: str | None = Field(default=None, min_length=1, max_length=20)
    metadata: dict[str, Any] | None = None
    date_after: str | None = Field(default=None, min_length=4, max_length=40)
    date_before: str | None = Field(default=None, min_length=4, max_length=40)
    min_chunk_size: int | None = Field(default=None, ge=0, le=100_000)

    @field_validator("date_after", "date_before")
    @classmethod
    def _iso_dates(cls, value: str | None) -> str | None:
        if value is not None and not _STORED.get():
            date_bound(value)
        return value


class RetrieverConfig(_TechniqueConfig):
    """`top_k` None means 5, or the reranker's `top_n` when a reranker follows."""

    primary: TechniqueId = DEFAULT_RETRIEVER
    top_k: int | None = Field(default=None, ge=1, le=MAX_RETRIEVAL_TOP_K)
    alpha: float = Field(default=DEFAULT_ALPHA, ge=0.0, le=1.0)
    mmr_lambda: float = Field(default=DEFAULT_MMR_LAMBDA, ge=0.0, le=1.0)
    fetch_k: int = Field(default=DEFAULT_FETCH_K, ge=1, le=MAX_FETCH_K)
    augmentation: Literal["multi_query", "hyde", "expansion"] | None = None
    variants: int = Field(default=DEFAULT_VARIANTS, ge=1, le=MAX_VARIANTS)
    children: list[TechniqueId] | None = Field(default=None, min_length=1, max_length=6)
    window: int = Field(default=DEFAULT_WINDOW, ge=0, le=MAX_WINDOW)
    parent_size: int = Field(default=DEFAULT_PARENT_SIZE, ge=1, le=MAX_PARENT_SIZE)
    rrf_k: int = Field(default=RRF_K, ge=1, le=1000)
    filters: FiltersConfig | None = None


class RerankerConfig(_TechniqueConfig):
    """`model` and `parameters` are those of `POST /rerank`, for the primary only. `top_n`
    candidates are reranked and `top_k` of them kept."""

    primary: TechniqueId = DEFAULT_RERANKER
    model: ModelId | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    top_n: int = Field(default=DEFAULT_CANDIDATES, ge=1, le=MAX_CANDIDATES)
    top_k: int = Field(default=DEFAULT_TOP_K, ge=1, le=MAX_CANDIDATES)

    @model_validator(mode="after")
    def _rules(self) -> Self:
        for name, ids in (
            ("primary", [self.primary]),
            ("techniques", [row.id for row in self.techniques]),
        ):
            if any(i.strip().lower() == _NO_RERANKER for i in ids):
                raise _invalid(
                    name, "'none' is not a reranker method: leave the reranker node out instead"
                )
        if self.top_k > self.top_n:
            raise _invalid("top_k", "top_k cannot be larger than top_n")
        return self


class GeneratorConfig(StrictModel):
    model: ModelId | None = None  # None: the server's `llm_model`
    system_prompt: str | None = Field(default=None, max_length=4000)  # added to our rules
    temperature: float = Field(default=DEFAULT_TEMPERATURE, ge=0.0, le=2.0)
    max_tokens: int = Field(default=DEFAULT_MAX_TOKENS, ge=1, le=4096)
    context_chunks: int = Field(default=DEFAULT_CONTEXT_CHUNKS, ge=1, le=MAX_CONTEXT_CHUNKS)
    context_chars: int = Field(default=ANSWER_PASSAGE_MAX_CHARS, ge=50, le=5000)


# --- graph -------------------------------------------------------------------------------------


class Position(StrictModel):
    x: float = Field(default=0.0, allow_inf_nan=False)
    y: float = Field(default=0.0, allow_inf_nan=False)


class NodeBase(StrictModel):
    id: NodeId
    label: str | None = Field(default=None, max_length=100)
    position: Position = Field(default_factory=Position)


class SourceNode(NodeBase):
    type: Literal["source"]
    config: SourceConfig = Field(default_factory=SourceConfig)


class ChunkerNode(NodeBase):
    type: Literal["chunker"]
    config: ChunkerConfig = Field(default_factory=ChunkerConfig)


class EmbedderNode(NodeBase):
    type: Literal["embedder"]
    config: EmbedderConfig = Field(default_factory=EmbedderConfig)


class VectorStoreNode(NodeBase):
    type: Literal["vector_store"]
    config: VectorStoreConfig = Field(default_factory=VectorStoreConfig)


class RetrieverNode(NodeBase):
    type: Literal["retriever"]
    config: RetrieverConfig = Field(default_factory=RetrieverConfig)


class RerankerNode(NodeBase):
    type: Literal["reranker"]
    config: RerankerConfig = Field(default_factory=RerankerConfig)


class GeneratorNode(NodeBase):
    type: Literal["generator"]
    config: GeneratorConfig = Field(default_factory=GeneratorConfig)


Node = Annotated[
    SourceNode
    | ChunkerNode
    | EmbedderNode
    | VectorStoreNode
    | RetrieverNode
    | RerankerNode
    | GeneratorNode,
    Field(discriminator="type"),
]

# In the order of `vocabulary.NODE_TYPES`.
NODE_MODELS: dict[str, type[NodeBase]] = {
    "source": SourceNode,
    "chunker": ChunkerNode,
    "embedder": EmbedderNode,
    "vector_store": VectorStoreNode,
    "retriever": RetrieverNode,
    "reranker": RerankerNode,
    "generator": GeneratorNode,
}
CONFIG_MODELS: dict[str, type[BaseModel]] = {
    "source": SourceConfig,
    "chunker": ChunkerConfig,
    "embedder": EmbedderConfig,
    "vector_store": VectorStoreConfig,
    "retriever": RetrieverConfig,
    "reranker": RerankerConfig,
    "generator": GeneratorConfig,
}


class Edge(StrictModel):
    """Identified by (source, target); `id` is stored as sent."""

    id: str | None = Field(default=None, max_length=200)
    source: NodeId
    target: NodeId


class Origin(StrictModel):
    """Where a graph came from, for display only."""

    kind: Literal["recommendation", "preset", "visualizer", "wizard"]
    ref: str | None = Field(default=None, max_length=200)


class PipelineSettings(StrictModel):
    queries_per_month: int = Field(default=1000, ge=1, le=10_000_000)
    origin: Origin | None = None


def check_references(nodes: Sequence[NodeBase], edges: Sequence[Edge]) -> None:
    """Node ids are unique and every edge joins two of them; a pydantic error otherwise."""
    ids = Counter(node.id for node in nodes)
    if any(count > 1 for count in ids.values()):
        raise PydanticCustomError(DUPLICATE_NODE_ID, "node ids must be unique")
    if any(e.source not in ids or e.target not in ids for e in edges):
        raise PydanticCustomError(
            UNKNOWN_EDGE_ENDPOINT, "every edge must join two nodes of the graph"
        )


class PipelineGraph(StrictModel):
    """A graph that can be stored. It may still be incomplete or invalid (`validate_graph`)."""

    nodes: list[Node] = Field(default_factory=list, max_length=MAX_NODES)
    edges: list[Edge] = Field(default_factory=list, max_length=MAX_EDGES)
    settings: PipelineSettings = Field(default_factory=PipelineSettings)

    @model_validator(mode="after")
    def _ids_resolve(self) -> Self:
        check_references(self.nodes, self.edges)
        return self


# --- reading a graph ---------------------------------------------------------------------------


def children_of(graph: PipelineGraph, node_id: str) -> list[Node]:
    """The nodes `node_id` feeds, in graph order."""
    targets = {edge.target for edge in graph.edges if edge.source == node_id}
    return [node for node in graph.nodes if node.id in targets]


def retrieval_depth(graph: PipelineGraph, node: RetrieverNode) -> int:
    """How many chunks `node` retrieves: its `top_k`, else 5, or enough candidates for the
    rerankers that follow it."""
    if node.config.top_k is not None:
        return node.config.top_k
    following = [c.config.top_n for c in children_of(graph, node.id) if isinstance(c, RerankerNode)]
    return max(following, default=DEFAULT_TOP_K)
