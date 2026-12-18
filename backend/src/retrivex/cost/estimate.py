"""Cost estimates (F-CST-01 .. F-CST-05). Pure: no FastAPI or DB imports.

Formulas (spec F-CST-01/02, prices from `cost.pricing`):

- chunks = ceil(chars / max(chunk_size - overlap, 1)); tokens = chars / 4. Embedding is charged on
  chars / 4 tokens, so the overlap re-embedding is not counted (the spec's simplification).
- contextual chunking adds per chunk 300 input and 100 output LLM tokens.
- per query: query embedding 30 tokens; HyDE 30 in / 200 out LLM and 200 embedding tokens;
  multi-query 30 in / 90 out and 3 x 30 embedding tokens; query expansion (not in the spec; our
  assumption) 30 in / 60 out and 60 embedding tokens; generation (top_k * avg_chunk_tokens + 30)
  in and 200 out; reranking a flat $0.001 for every reranker type.

Ingestion totals are rounded to 6 decimals (spec); per-query values to 8, because a query costs
a fraction of a cent. Monthly projections are rounded to 6.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from retrivex.cost.pricing import (
    CHARS_PER_TOKEN,
    RERANK_PRICE_PER_QUERY,
    UnknownModelError,
    chat_price,
    embedding_price,
)

Augmentation = Literal["hyde", "multi_query", "expansion"]

DEFAULT_CHUNK_SIZE = 512
DEFAULT_OVERLAP = 50
DEFAULT_TOP_K = 5
DEFAULT_AVG_CHUNK_TOKENS = 200
DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"
DEFAULT_LLM_MODEL = "gpt-4o-mini"
STANDARD_MONTHLY_VOLUMES = (1_000, 10_000)

CONTEXT_INPUT_TOKENS = 300
CONTEXT_OUTPUT_TOKENS = 100
QUERY_EMBED_TOKENS = 30
GENERATION_PROMPT_TOKENS = 30
GENERATION_OUTPUT_TOKENS = 200


@dataclass(frozen=True)
class AugmentationTokens:
    llm_input: int
    llm_output: int
    embed: int


AUGMENTATION_TOKENS: dict[str, AugmentationTokens] = {
    "hyde": AugmentationTokens(30, 200, 200),
    "multi_query": AugmentationTokens(30, 90, 3 * 30),
    "expansion": AugmentationTokens(30, 60, 60),
}


def _per_million(tokens: float, price: float) -> float:
    return tokens / 1_000_000 * price


@dataclass(frozen=True)
class IngestionEstimate:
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


@dataclass(frozen=True)
class Projection:
    queries: int
    total_cost: float


@dataclass(frozen=True)
class QueryEstimate:
    top_k: int
    avg_chunk_tokens: int
    embedding_model: str
    llm_model: str | None
    rerank: bool
    augmentation: list[str]
    generation_input_tokens: int | None
    per_query_cost: float
    breakdown: dict[str, float]
    monthly: list[Projection] = field(default_factory=list)


def estimate_chunks(doc_chars: int, chunk_size: int, overlap: int) -> int:
    """Chunk count from the stride: ceil(chars / max(chunk_size - overlap, 1))."""
    step = max(chunk_size - overlap, 1)
    return math.ceil(doc_chars / step)


def ingestion(
    doc_chars: int,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    overlap: int = DEFAULT_OVERLAP,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
    contextual: bool = False,
    llm_model: str | None = DEFAULT_LLM_MODEL,
) -> IngestionEstimate:
    """F-CST-01. Raises `UnknownModelError` for a model that is not priced (never 0.0)."""
    embed_price = embedding_price(embedding_model)
    chunks = estimate_chunks(doc_chars, chunk_size, overlap)
    tokens = doc_chars / CHARS_PER_TOKEN
    embedding_cost = _per_million(tokens, embed_price)
    contextual_cost = 0.0
    context_in = context_out = 0
    used_llm: str | None = None
    if contextual:
        used_llm = llm_model or DEFAULT_LLM_MODEL
        price = chat_price(used_llm)
        context_in = chunks * CONTEXT_INPUT_TOKENS
        context_out = chunks * CONTEXT_OUTPUT_TOKENS
        contextual_cost = _per_million(context_in, price.input_per_million) + _per_million(
            context_out, price.output_per_million
        )
    total = round(embedding_cost + contextual_cost, 6)
    return IngestionEstimate(
        doc_char_count=doc_chars,
        chunk_size=chunk_size,
        overlap=overlap,
        embedding_model=embedding_model,
        contextual_chunking=contextual,
        llm_model=used_llm,
        estimated_chunks=chunks,
        estimated_tokens=tokens,
        embedding_cost=round(embedding_cost, 6),
        contextual_chunking_cost=round(contextual_cost, 6),
        total_ingestion_cost=total,
        breakdown={
            "stride": max(chunk_size - overlap, 1),
            "embedding_tokens": tokens,
            "embedding_price_per_million": embed_price,
            "contextual_input_tokens": context_in,
            "contextual_output_tokens": context_out,
            "chars_per_token": CHARS_PER_TOKEN,
        },
    )


def query(
    top_k: int = DEFAULT_TOP_K,
    avg_chunk_tokens: int = DEFAULT_AVG_CHUNK_TOKENS,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
    rerank: bool = False,
    augmentation: Sequence[str] = (),
    llm_model: str | None = DEFAULT_LLM_MODEL,
    queries_per_month: int | None = None,
    generate: bool = True,
) -> QueryEstimate:
    """F-CST-02 plus monthly projections for 1,000, 10,000 and `queries_per_month`.

    `generate=False` drops the generation step (a pipeline without a generator node). The LLM
    model is priced only when something uses it (generation or an augmentation).
    """
    unique_aug = list(dict.fromkeys(augmentation))
    for name in unique_aug:
        if name not in AUGMENTATION_TOKENS:
            raise ValueError(f"unknown augmentation {name!r}")
    embed_price = embedding_price(embedding_model)
    needs_llm = generate or bool(unique_aug)
    used_llm = (llm_model or DEFAULT_LLM_MODEL) if needs_llm else None
    price = chat_price(used_llm) if used_llm is not None else None

    breakdown: dict[str, float] = {"query_embedding": _per_million(QUERY_EMBED_TOKENS, embed_price)}
    aug_llm = aug_embed = 0.0
    for name in unique_aug:
        tokens = AUGMENTATION_TOKENS[name]
        assert price is not None
        aug_llm += _per_million(tokens.llm_input, price.input_per_million) + _per_million(
            tokens.llm_output, price.output_per_million
        )
        aug_embed += _per_million(tokens.embed, embed_price)
    breakdown["augmentation_llm"] = aug_llm
    breakdown["augmentation_embedding"] = aug_embed
    generation_input: int | None = None
    generation = 0.0
    if generate:
        assert price is not None
        generation_input = top_k * avg_chunk_tokens + GENERATION_PROMPT_TOKENS
        generation = _per_million(generation_input, price.input_per_million) + _per_million(
            GENERATION_OUTPUT_TOKENS, price.output_per_million
        )
    breakdown["generation"] = generation
    breakdown["rerank"] = RERANK_PRICE_PER_QUERY if rerank else 0.0
    rounded = {key: round(value, 8) for key, value in breakdown.items()}
    per_query = round(sum(breakdown.values()), 8)

    volumes = list(STANDARD_MONTHLY_VOLUMES)
    if queries_per_month is not None and queries_per_month not in volumes:
        volumes.append(queries_per_month)
    return QueryEstimate(
        top_k=top_k,
        avg_chunk_tokens=avg_chunk_tokens,
        embedding_model=embedding_model,
        llm_model=used_llm,
        rerank=rerank,
        augmentation=unique_aug,
        generation_input_tokens=generation_input,
        per_query_cost=per_query,
        breakdown=rounded,
        monthly=[Projection(q, round(per_query * q, 6)) for q in volumes],
    )


@dataclass(frozen=True)
class ConfigEstimate:
    index: int
    config: dict[str, Any]
    ingestion: IngestionEstimate
    query: QueryEstimate


def compare(doc_chars: int, configs: Sequence[Mapping[str, Any]]) -> list[ConfigEstimate]:
    """F-CST-03: one result per config in input order, F-CST-01 and F-CST-02 combined.

    A config may set chunk_size, overlap, top_k, avg_chunk_tokens, embedding_model, llm_model and
    the optional contextual_chunking, rerank, augmentation and queries_per_month. Missing keys
    take the spec defaults.
    """
    if not configs:
        raise ValueError("at least one config is required")
    results: list[ConfigEstimate] = []
    for index, cfg in enumerate(configs):
        embedding_model = cfg.get("embedding_model") or DEFAULT_EMBEDDING_MODEL
        llm_model = cfg.get("llm_model") or DEFAULT_LLM_MODEL
        resolved = {
            "chunk_size": cfg.get("chunk_size", DEFAULT_CHUNK_SIZE),
            "overlap": cfg.get("overlap", DEFAULT_OVERLAP),
            "top_k": cfg.get("top_k", DEFAULT_TOP_K),
            "avg_chunk_tokens": cfg.get("avg_chunk_tokens", DEFAULT_AVG_CHUNK_TOKENS),
            "embedding_model": embedding_model,
            "llm_model": llm_model,
            "contextual_chunking": bool(cfg.get("contextual_chunking", False)),
            "rerank": bool(cfg.get("rerank", False)),
            "augmentation": list(cfg.get("augmentation") or []),
            "queries_per_month": cfg.get("queries_per_month"),
        }
        results.append(
            ConfigEstimate(
                index=index,
                config=resolved,
                ingestion=ingestion(
                    doc_chars,
                    resolved["chunk_size"],
                    resolved["overlap"],
                    embedding_model,
                    resolved["contextual_chunking"],
                    llm_model,
                ),
                query=query(
                    resolved["top_k"],
                    resolved["avg_chunk_tokens"],
                    embedding_model,
                    resolved["rerank"],
                    resolved["augmentation"],
                    llm_model,
                    resolved["queries_per_month"],
                ),
            )
        )
    return results


@dataclass(frozen=True)
class Volume:
    """What a pipeline cost is scaled by: the document size and the monthly query count."""

    doc_char_count: int
    queries_per_month: int = 1_000


@dataclass(frozen=True)
class GraphCost:
    status: Literal["ok", "unpriced"]
    ingestion: IngestionEstimate | None
    query: QueryEstimate | None
    monthly_query_cost: float
    estimated_cost: float  # one-off ingestion + one month of queries
    notes: list[str]
    errors: list[dict[str, str]]


def _nodes(graph: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    nodes = graph.get("nodes")
    if not isinstance(nodes, list):
        return []
    return [n for n in nodes if isinstance(n, Mapping)]


def _first(nodes: list[Mapping[str, Any]], node_type: str) -> Mapping[str, Any] | None:
    return next((n for n in nodes if n.get("type") == node_type), None)


def _config(node: Mapping[str, Any] | None) -> Mapping[str, Any]:
    cfg = node.get("config") if node else None
    return cfg if isinstance(cfg, Mapping) else {}


def _int(value: Any, default: int) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def pipeline_graph_cost(graph: Mapping[str, Any], volume: Volume) -> GraphCost:
    """F-CST-05: cost of a pipeline graph from its configured models and the volume.

    `graph` is `{"nodes": [{"id", "type", "config": {...}}, ...]}` (the P24 shape). Read from the
    node configs: chunker `chunk_size`, `overlap`, `contextual`; embedder `model`; retriever
    `top_k`, `avg_chunk_tokens`, `augmentation` (list); reranker presence; generator `model`.
    Without an embedder node nothing can be priced: `status="unpriced"` and an error entry, never
    a zero. A model missing from the price table is reported the same way (naming the node).
    """
    nodes = _nodes(graph)
    embedder = _first(nodes, "embedder")
    errors: list[dict[str, str]] = []
    notes: list[str] = []
    if embedder is None:
        errors.append({"node_id": "", "code": "NO_EMBEDDER", "message": "no embedder node"})
        return GraphCost("unpriced", None, None, 0.0, 0.0, notes, errors)

    chunker_cfg = _config(_first(nodes, "chunker"))
    embedder_cfg = _config(embedder)
    retriever_cfg = _config(_first(nodes, "retriever"))
    generator = _first(nodes, "generator")
    generator_cfg = _config(generator)
    embedding_model = embedder_cfg.get("model")
    embedding_model = embedding_model if isinstance(embedding_model, str) else None
    if embedding_model is None:
        errors.append(
            {
                "node_id": str(embedder.get("id", "")),
                "code": "MODEL_NOT_SET",
                "message": "the embedder has no model configured",
            }
        )
        return GraphCost("unpriced", None, None, 0.0, 0.0, notes, errors)
    llm_model = generator_cfg.get("model")
    llm_model = llm_model if isinstance(llm_model, str) else DEFAULT_LLM_MODEL
    augmentation = [a for a in retriever_cfg.get("augmentation") or [] if a in AUGMENTATION_TOKENS]
    contextual = bool(chunker_cfg.get("contextual", False))
    try:
        ing = ingestion(
            volume.doc_char_count,
            _int(chunker_cfg.get("chunk_size"), DEFAULT_CHUNK_SIZE),
            _int(chunker_cfg.get("overlap"), DEFAULT_OVERLAP),
            embedding_model,
            contextual,
            llm_model,
        )
        qry = query(
            _int(retriever_cfg.get("top_k"), DEFAULT_TOP_K),
            _int(retriever_cfg.get("avg_chunk_tokens"), DEFAULT_AVG_CHUNK_TOKENS),
            embedding_model,
            _first(nodes, "reranker") is not None,
            augmentation,
            llm_model,
            volume.queries_per_month,
            generate=generator is not None,
        )
    except UnknownModelError as exc:
        node = embedder if exc.kind == "embedding" else (generator or embedder)
        errors.append(
            {"node_id": str(node.get("id", "")), "code": "UNKNOWN_MODEL", "message": str(exc)}
        )
        return GraphCost("unpriced", None, None, 0.0, 0.0, notes, errors)
    if generator is None:
        notes.append("no generator node: generation is not priced")
    monthly = round(qry.per_query_cost * volume.queries_per_month, 6)
    return GraphCost(
        status="ok",
        ingestion=ing,
        query=qry,
        monthly_query_cost=monthly,
        estimated_cost=round(ing.total_ingestion_cost + monthly, 6),
        notes=notes,
        errors=errors,
    )
