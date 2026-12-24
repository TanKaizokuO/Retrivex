"""What a preset holds and the pipeline graph it describes (F-PRE-04, F-PRE-05).

A configuration is made of the pipeline's own node configs, so every option in it is either
interpreted by the engine or refused: there is no second schema.

Pure: no FastAPI or database imports.
"""

from itertools import pairwise
from typing import Literal

from pydantic import Field

from retrivex.pipeline.build import linear_graph
from retrivex.pipeline.schema import (
    ChunkerConfig,
    EmbedderConfig,
    GeneratorConfig,
    ModelId,
    PipelineGraph,
    RerankerConfig,
    RetrieverConfig,
    StrictModel,
)

PresetCategory = Literal["qa", "search", "analysis", "chatbot"]
CATEGORIES: tuple[str, ...] = ("qa", "search", "analysis", "chatbot")


class PresetConfiguration(StrictModel):
    """The configs of the nodes a preset sets. The source is the whole project and the vector
    store has no options. `reranker` null: the graph has no reranker node.

    The four others are required: a configuration replaces another as a whole, so a part left out
    must not be filled with defaults."""

    chunker: ChunkerConfig
    embedder: EmbedderConfig
    retriever: RetrieverConfig
    reranker: RerankerConfig | None = None
    generator: GeneratorConfig


class Recommended(StrictModel):
    """The real-model choice of a preset, applied only with `use_recommended`. `llm_model` is
    never applied."""

    embedding_model: ModelId | None = None
    reranker: RerankerConfig | None = None
    llm_model: ModelId | None = None


class ExpectedMetrics(StrictModel):
    """The product spec's estimate for hosted models. Never a measurement."""

    accuracy_min: float = Field(ge=0.0, le=1.0)
    accuracy_max: float = Field(ge=0.0, le=1.0)
    latency_ms: int = Field(ge=0)
    cost_per_1000_queries_usd: float = Field(ge=0.0)
    measured: Literal[False]
    source: str = Field(min_length=1, max_length=200)


Name = Field(min_length=1, max_length=100)
TextList = Field(max_length=30)


class BuiltinPreset(StrictModel):
    """One file of `presets/builtin/`. `version` goes up when its content changes: seeding only
    replaces a row with a higher version."""

    builtin_key: str = Field(pattern=r"^[a-z0-9-]{1,50}$")
    version: int = Field(ge=1)
    name: str = Name
    category: PresetCategory
    description: str = Field(min_length=1, max_length=2000)
    use_cases: list[str] = TextList
    document_types: list[str] = TextList
    tags: list[str] = TextList
    configuration: PresetConfiguration
    recommended: Recommended
    limitations: list[str] = TextList
    expected_metrics: ExpectedMetrics


def to_graph(configuration: PresetConfiguration, *, ref: str) -> PipelineGraph:
    """The linear graph of `configuration`: 7 nodes with a reranker, 6 without, with edge ids
    `e_<source>_<target>` (F-PRE-04.3). `ref` names the preset in `settings.origin`."""
    reranker = configuration.reranker
    graph = linear_graph(
        chunker=configuration.chunker.model_dump(mode="json"),
        embedder=configuration.embedder.model_dump(mode="json"),
        retriever=configuration.retriever.model_dump(mode="json"),
        reranker=False if reranker is None else reranker.model_dump(mode="json"),
        generator=configuration.generator.model_dump(mode="json"),
        settings={"origin": {"kind": "preset", "ref": ref}},
    )
    for edge, (source, target) in zip(graph.edges, pairwise(graph.nodes), strict=True):
        edge.id = f"e_{source.id}_{target.id}"
    return graph


def with_recommended(
    configuration: PresetConfiguration, recommended: Recommended
) -> PresetConfiguration:
    """A copy of `configuration` with the recommended embedder and reranker. With a reranker the
    retriever fetches its `top_n` candidates."""
    out = configuration.model_copy(deep=True)
    if recommended.embedding_model is not None:
        out.embedder.model = recommended.embedding_model
    if recommended.reranker is not None:
        out.reranker = recommended.reranker.model_copy(deep=True)
        out.retriever.top_k = out.reranker.top_n
    return out
