"""The linear pipeline: source, chunker, embedder, vector store, retriever, reranker, generator."""

from collections.abc import Mapping
from itertools import pairwise
from typing import Any, Literal

from retrivex.pipeline.schema import NODE_MODELS, PipelineGraph

X_STEP = 260


def linear_graph(
    *,
    chunker: Mapping[str, Any] | None = None,
    embedder: Mapping[str, Any] | None = None,
    retriever: Mapping[str, Any] | None = None,
    reranker: Mapping[str, Any] | Literal[False] | None = None,
    generator: Mapping[str, Any] | None = None,
    source: Mapping[str, Any] | None = None,
    settings: Mapping[str, Any] | None = None,
) -> PipelineGraph:
    """A linear graph from config dicts; None means the defaults. Raises `ValidationError` for a
    bad config.

    All 7 nodes, or 6 with `reranker=False`. A BM25 reranker is added by default, but it is not
    advice (it lowered ranking quality with a neural embedder): callers pass `reranker=False`
    unless a reranker was chosen. "No reranker" is that, never a method named `none`.
    """
    configs: dict[str, Mapping[str, Any] | None] = {
        "source": source,
        "chunker": chunker,
        "embedder": embedder,
        "vector_store": None,
        "retriever": retriever,
        "reranker": reranker or None,
        "generator": generator,
    }
    types = [t for t in NODE_MODELS if not (t == "reranker" and reranker is False)]
    return PipelineGraph.model_validate(
        {
            "nodes": [
                {
                    "id": f"{node_type}-1",
                    "type": node_type,
                    "position": {"x": X_STEP * index, "y": 0},
                    "config": dict(configs[node_type] or {}),
                }
                for index, node_type in enumerate(types)
            ],
            "edges": [{"source": f"{a}-1", "target": f"{b}-1"} for a, b in pairwise(types)],
            "settings": dict(settings or {}),
        }
    )
