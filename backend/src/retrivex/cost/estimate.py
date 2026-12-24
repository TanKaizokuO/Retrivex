"""Cost estimates (F-CST-01 .. F-CST-05). Pure: no FastAPI or DB imports.

Formulas (spec F-CST-01/02 with the corrections of review A3, prices from `cost.pricing`):

- chunks = ceil(chars / max(chunk_size - overlap, 1)); `estimated_tokens` = chars / 4.
- Embedding is charged on everything that is embedded, at 4 characters per token: every chunk
  with its overlap; for semantic chunking the sentences and then the chunks (no overlap); for
  sentence-window chunking the repeated sentences; with contextual chunking also each context
  (100 tokens).
- Contextual chunking sends per chunk (min(chars, max_doc_chars) + chunk_size + the prompt) / 4
  input tokens and gets 100 output tokens (the spec's flat 300 input was 5 to 11 times too low).
- Contextual and augmentation calls run on the server's utility model (`llm_model` setting), not
  on the generator's model.
- per query: query embedding 30 tokens; HyDE 30 in / 200 out LLM and 200 embedding tokens;
  multi-query 30 in / 90 out and 3 x 30 embedding tokens; query expansion (not in the spec; our
  assumption) 30 in / 60 out and 60 embedding tokens; generation (top_k * avg_chunk_tokens + 30)
  in and 200 out; reranking by method (`cost.rerank`), or the flat $0.001 when an estimate only
  says that there is a reranker.

Ingestion totals are rounded to 6 decimals (spec); per-query values to 8, because a query costs
a fraction of a cent. Monthly projections are rounded to 6. A paid amount that would round to 0
is kept as it is, so only free work shows as 0.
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
from retrivex.cost.rerank import (
    DEFAULT_CANDIDATES,
    RerankSpec,
    UnknownTechniqueError,
    rerank_cost,
)

Augmentation = Literal["hyde", "multi_query", "expansion"]

DEFAULT_CHUNK_SIZE = 512
DEFAULT_OVERLAP = 50
DEFAULT_TOP_K = 5
DEFAULT_AVG_CHUNK_TOKENS = 200
DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"
DEFAULT_LLM_MODEL = "gpt-4o-mini"
STANDARD_MONTHLY_VOLUMES = (1_000, 10_000)

CONTEXT_OUTPUT_TOKENS = 100
CONTEXT_PROMPT_OVERHEAD_CHARS = 600  # system prompt, instruction, tags and hints of one call
DEFAULT_MAX_DOC_CHARS = 24_000  # the `contextual_max_doc_chars` setting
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


def money(value: float, digits: int = 6) -> float:
    """`value` rounded, except that a paid amount never rounds to 0 (review A3-9)."""
    rounded = round(value, digits)
    return rounded if rounded or not value else value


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


def _embedded_chars(
    doc_chars: int,
    chunks: int,
    overlap: int,
    method: str | None,
    window: int,
    window_overlap: int,
) -> float:
    """Characters sent to the embedding model while chunking and indexing."""
    if method == "semantic":  # the sentences to find the breaks, then the chunks; no overlap
        return 2 * doc_chars
    if method == "sentence_window":  # every window repeats sentences of the one before
        size = window or DEFAULT_SENTENCE_WINDOW
        return doc_chars * size / max(size - window_overlap, 1)
    return doc_chars + overlap * max(chunks - 1, 0)


def ingestion(
    doc_chars: int,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    overlap: int = DEFAULT_OVERLAP,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
    contextual: bool = False,
    llm_model: str | None = DEFAULT_LLM_MODEL,
    *,
    max_doc_chars: int = DEFAULT_MAX_DOC_CHARS,
    method: str | None = None,
    window: int = 0,
    window_overlap: int = 0,
) -> IngestionEstimate:
    """F-CST-01. Raises `UnknownModelError` for a model that is not priced (never 0.0).

    `llm_model` writes the contexts (the server's utility model). `method` is the chunking method
    (the base method under contextual) when it is known; `window` and `window_overlap` are the
    sentence-window ones.
    """
    embed_price = embedding_price(embedding_model)
    chunks = estimate_chunks(doc_chars, chunk_size, overlap)
    tokens = doc_chars / CHARS_PER_TOKEN
    repeated = min(overlap, chunk_size - max(chunk_size - overlap, 1))
    embed_tokens = (
        _embedded_chars(doc_chars, chunks, repeated, method, window, window_overlap)
        / CHARS_PER_TOKEN
    )
    contextual_cost = 0.0
    context_in = context_out = 0
    used_llm: str | None = None
    if contextual:
        used_llm = llm_model or DEFAULT_LLM_MODEL
        price = chat_price(used_llm)
        call_chars = (
            min(doc_chars, max_doc_chars)
            + min(chunk_size, doc_chars)
            + CONTEXT_PROMPT_OVERHEAD_CHARS
        )
        context_in = math.ceil(chunks * call_chars / CHARS_PER_TOKEN)
        context_out = chunks * CONTEXT_OUTPUT_TOKENS
        embed_tokens += context_out  # the context is embedded with its chunk
        contextual_cost = _per_million(context_in, price.input_per_million) + _per_million(
            context_out, price.output_per_million
        )
    embedding_cost = _per_million(embed_tokens, embed_price)
    return IngestionEstimate(
        doc_char_count=doc_chars,
        chunk_size=chunk_size,
        overlap=overlap,
        embedding_model=embedding_model,
        contextual_chunking=contextual,
        llm_model=used_llm,
        estimated_chunks=chunks,
        estimated_tokens=tokens,
        embedding_cost=money(embedding_cost),
        contextual_chunking_cost=money(contextual_cost),
        total_ingestion_cost=money(embedding_cost + contextual_cost),
        breakdown={
            "stride": max(chunk_size - overlap, 1),
            "embedding_tokens": embed_tokens,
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
    rerank: bool | RerankSpec = False,
    augmentation: Sequence[str] = (),
    llm_model: str | None = DEFAULT_LLM_MODEL,
    queries_per_month: int | None = None,
    generate: bool = True,
    *,
    utility_model: str | None = None,
) -> QueryEstimate:
    """F-CST-02 plus monthly projections for 1,000, 10,000 and `queries_per_month`.

    `generate=False` drops the generation step (a pipeline without a generator node). `llm_model`
    generates; augmentations and LLM rerankers run on `utility_model` (the server's `llm_model`).
    A model is priced only when something uses it. `rerank` True means an unnamed reranker (the
    flat rate); a `RerankSpec` is priced by its method.
    """
    unique_aug = list(dict.fromkeys(augmentation))
    for name in unique_aug:
        if name not in AUGMENTATION_TOKENS:
            raise ValueError(f"unknown augmentation {name!r}")
    embed_price = embedding_price(embedding_model)
    utility = utility_model or DEFAULT_LLM_MODEL
    generator = (llm_model or DEFAULT_LLM_MODEL) if generate else None
    price = chat_price(generator) if generator is not None else None
    utility_price = chat_price(utility) if unique_aug else None

    breakdown: dict[str, float] = {"query_embedding": _per_million(QUERY_EMBED_TOKENS, embed_price)}
    aug_llm = aug_embed = 0.0
    for name in unique_aug:
        tokens = AUGMENTATION_TOKENS[name]
        assert utility_price is not None
        aug_llm += _per_million(tokens.llm_input, utility_price.input_per_million) + _per_million(
            tokens.llm_output, utility_price.output_per_million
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
    if isinstance(rerank, RerankSpec):
        breakdown["rerank"] = rerank_cost(
            rerank, utility_model=utility, embedding_model=embedding_model
        )
    else:
        breakdown["rerank"] = RERANK_PRICE_PER_QUERY if rerank else 0.0
    rounded = {key: money(value, 8) for key, value in breakdown.items()}
    per_query = money(sum(breakdown.values()), 8)

    volumes = list(STANDARD_MONTHLY_VOLUMES)
    if queries_per_month is not None and queries_per_month not in volumes:
        volumes.append(queries_per_month)
    return QueryEstimate(
        top_k=top_k,
        avg_chunk_tokens=avg_chunk_tokens,
        embedding_model=embedding_model,
        llm_model=generator or (utility if unique_aug else None),
        rerank=bool(rerank),
        augmentation=unique_aug,
        generation_input_tokens=generation_input,
        per_query_cost=per_query,
        breakdown=rounded,
        monthly=[Projection(q, money(per_query * q)) for q in volumes],
    )


@dataclass(frozen=True)
class ConfigEstimate:
    index: int
    config: dict[str, Any]
    ingestion: IngestionEstimate
    query: QueryEstimate


def compare(
    doc_chars: int,
    configs: Sequence[Mapping[str, Any]],
    *,
    utility_model: str | None = None,
    max_doc_chars: int = DEFAULT_MAX_DOC_CHARS,
) -> list[ConfigEstimate]:
    """F-CST-03: one result per config in input order, F-CST-01 and F-CST-02 combined.

    A config may set chunk_size, overlap, top_k, avg_chunk_tokens, embedding_model, llm_model and
    the optional contextual_chunking, rerank, augmentation and queries_per_month. Missing keys
    take the spec defaults. `llm_model` is the generator's; contexts and augmentations are
    priced at `utility_model` (the server's `llm_model`).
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
                    utility_model or DEFAULT_LLM_MODEL,
                    max_doc_chars=max_doc_chars,
                ),
                query=query(
                    resolved["top_k"],
                    resolved["avg_chunk_tokens"],
                    embedding_model,
                    resolved["rerank"],
                    resolved["augmentation"],
                    llm_model,
                    resolved["queries_per_month"],
                    utility_model=utility_model,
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


# What a pipeline graph may name. A test compares these with the registries: a name that is not
# here has an unknown cost, so the graph is `unpriced` rather than priced as if it were plain.
CHUNKING_METHODS = frozenset(
    {
        "fixed",
        "sentence",
        "paragraph",
        "recursive",
        "heading_based",
        "code_aware",
        "sentence_window",
        "semantic",
        "contextual",
    }
)
RETRIEVAL_METHODS = frozenset(
    {
        "semantic",
        "vector",
        "keyword",
        "hybrid",
        "mmr",
        "parent_document",
        "metadata_filter",
        "sentence_window",
        "ensemble",
        "multi_query",
        "hyde",
        "query_expansion",
    }
)
# Retrieval methods that augment the query by themselves.
IMPLIED_AUGMENTATION = {
    "multi_query": "multi_query",
    "hyde": "hyde",
    "query_expansion": "expansion",
}
# Defaults of the pipeline node configs (`pipeline.schema`).
DEFAULT_CONTEXT_CHUNKS = 5
DEFAULT_CONTEXT_CHARS = 600
DEFAULT_PARENT_SIZE = 2_000
DEFAULT_SENTENCE_WINDOW = 3  # sentences per window of the chunker, and each side in retrieval
SENTENCE_CHARS = 100  # assumed length of one sentence of a sentence-window passage
CONTEXT_CHARS_PER_CHUNK = CONTEXT_OUTPUT_TOKENS * CHARS_PER_TOKEN
MAX_NODE_NUMBER = 1_000_000


class _Numbers:
    """Whole numbers of a node config; a value that cannot be read is noted, never silent."""

    def __init__(self, notes: list[str]) -> None:
        self._notes = notes

    def __call__(
        self, node: str, cfg: Mapping[str, Any], key: str, default: int, minimum: int = 1
    ) -> int:
        value = cfg.get(key)
        if value is None:
            return default
        number: int | None = None
        if not isinstance(value, bool) and (
            isinstance(value, int)
            or (isinstance(value, float) and value.is_integer())
            or (isinstance(value, str) and value.strip().isdecimal() and len(value) < 10)
        ):
            number = int(value)
        if number is None or not minimum <= number <= MAX_NODE_NUMBER:
            self._notes.append(f"{node}.{key} is not a usable whole number: {default} is priced")
            return default
        return number


def _technique(
    cfg: Mapping[str, Any], stage: str, known: frozenset[str] | None = None
) -> str | None:
    """The node's `primary` (or `method`), None when it names none."""
    value = cfg.get("primary", cfg.get("method"))
    if value is None:
        return None
    if not isinstance(value, str) or (known is not None and value not in known):
        raise UnknownTechniqueError(stage, str(value))
    return value


def _augmentations(cfg: Mapping[str, Any], primary: str | None) -> list[str]:
    value = cfg.get("augmentation")
    if value is None:
        names: list[Any] = []
    elif isinstance(value, str):
        names = [value]
    elif isinstance(value, list | tuple):
        names = list(value)
    else:
        raise UnknownTechniqueError("augmentation", str(value))
    if primary in IMPLIED_AUGMENTATION:
        names.append(IMPLIED_AUGMENTATION[primary])
    out: list[str] = []
    for name in names:
        key = "expansion" if name == "query_expansion" else name
        if not isinstance(key, str) or key not in AUGMENTATION_TOKENS:
            raise UnknownTechniqueError("augmentation", str(name))
        out.append(key)
    return list(dict.fromkeys(out))


def pipeline_graph_cost(
    graph: Mapping[str, Any],
    volume: Volume,
    *,
    utility_model: str = DEFAULT_LLM_MODEL,
    max_doc_chars: int = DEFAULT_MAX_DOC_CHARS,
    default_embedding_model: str | None = None,
) -> GraphCost:
    """F-CST-05: cost of a pipeline graph from its configured models and the volume.

    `graph` is `{"nodes": [{"id", "type", "config": {...}}, ...]}` (the P24 shape). Read from the
    node configs: chunker `primary`, `chunk_size`, `overlap`, `contextual`, `base_method` and the
    window settings; embedder `model`; retriever `primary`, `augmentation` (a name or a list),
    `top_k`, `children`, `parent_size`, `window`, `avg_chunk_tokens`; reranker `primary`, `model`,
    `parameters`, `top_n`, `top_k`; generator `model`, `context_chunks`, `context_chars`.

    The generator receives min(retrieval depth, reranker `top_k`, `context_chunks`) passages of at
    most `context_chars` characters. Contexts, augmentations and LLM rerankers without a model run
    on `utility_model`. Without an embedder node, or with a model or technique that has no price,
    nothing is priced: `status="unpriced"` and an error entry naming the node, never a zero.
    """
    nodes = _nodes(graph)
    notes: list[str] = []
    embedder = _first(nodes, "embedder")

    def unpriced(node: Mapping[str, Any] | None, code: str, message: str) -> GraphCost:
        node_id = str(node.get("id", "")) if node is not None else ""
        error = {"node_id": node_id, "code": code, "message": message}
        return GraphCost("unpriced", None, None, 0.0, 0.0, notes, [error])

    if embedder is None:
        return unpriced(None, "NO_EMBEDDER", "no embedder node")
    embedding_model = _config(embedder).get("model")
    if not isinstance(embedding_model, str):
        return unpriced(embedder, "MODEL_NOT_SET", "the embedder has no model configured")

    chunker = _first(nodes, "chunker")
    retriever = _first(nodes, "retriever")
    reranker = _first(nodes, "reranker")
    generator = _first(nodes, "generator")
    chunker_cfg, retriever_cfg = _config(chunker), _config(retriever)
    reranker_cfg, generator_cfg = _config(reranker), _config(generator)
    number = _Numbers(notes)

    llm_model = generator_cfg.get("model")
    llm_model = llm_model if isinstance(llm_model, str) else utility_model

    # --- chunking and embedding -------------------------------------------------------------
    chunk_size = number("chunker", chunker_cfg, "chunk_size", DEFAULT_CHUNK_SIZE)
    overlap = number("chunker", chunker_cfg, "overlap", DEFAULT_OVERLAP, minimum=0)
    flag = chunker_cfg.get("contextual", False)
    if not isinstance(flag, bool):
        notes.append("chunker.contextual is not true or false: it is priced as true")
        flag = True
    try:
        method = _technique(chunker_cfg, "chunking", CHUNKING_METHODS)
        contextual = flag or method == "contextual"
        if method == "contextual":
            base = chunker_cfg.get("base_method")
            method = _technique({"primary": base}, "chunking", CHUNKING_METHODS)
        ing = ingestion(
            volume.doc_char_count,
            chunk_size,
            overlap,
            embedding_model,
            contextual,
            utility_model,
            max_doc_chars=max_doc_chars,
            method=method,
            window=number("chunker", chunker_cfg, "window_size", 0, minimum=0),
            window_overlap=number("chunker", chunker_cfg, "window_overlap", 0, minimum=0),
        )
    except UnknownTechniqueError as exc:
        return unpriced(chunker, "UNKNOWN_TECHNIQUE", str(exc))
    except UnknownModelError as exc:
        node = embedder if exc.kind == "embedding" else (chunker or embedder)
        return unpriced(node, "UNKNOWN_MODEL", str(exc))

    # --- what is retrieved, reranked and sent to the generator --------------------------------
    try:
        primary = _technique(retriever_cfg, "retrieval", RETRIEVAL_METHODS)
        augmentation = _augmentations(retriever_cfg, primary)
    except UnknownTechniqueError as exc:
        return unpriced(retriever, "UNKNOWN_TECHNIQUE", str(exc))
    top_n = number("reranker", reranker_cfg, "top_n", DEFAULT_CANDIDATES)
    default_depth = top_n if reranker is not None else DEFAULT_TOP_K
    depth = number("retriever", retriever_cfg, "top_k", default_depth)
    kept = depth
    if reranker is not None:
        kept = min(kept, number("reranker", reranker_cfg, "top_k", DEFAULT_TOP_K))
    if generator is not None:
        context_chunks = number(
            "generator", generator_cfg, "context_chunks", DEFAULT_CONTEXT_CHUNKS
        )
        kept = min(kept, context_chunks)
    context_chars = number("generator", generator_cfg, "context_chars", DEFAULT_CONTEXT_CHARS)

    children = retriever_cfg.get("children")
    methods = [primary]
    if primary == "ensemble" and isinstance(children, list):
        methods = children
    passage_chars = chunk_size  # what a reranker is given
    if "parent_document" in methods:  # neighbours are joined up to `parent_size`
        parent = number("retriever", retriever_cfg, "parent_size", DEFAULT_PARENT_SIZE)
        passage_chars = max(chunk_size, parent)
    prompt_chars = passage_chars
    if "sentence_window" in methods:  # sentences around the best one, past the chunk's edges
        window = number("retriever", retriever_cfg, "window", DEFAULT_SENTENCE_WINDOW, minimum=0)
        prompt_chars = max(prompt_chars, (2 * window + 1) * SENTENCE_CHARS)
    passage_tokens = max(1, min(prompt_chars, context_chars) // CHARS_PER_TOKEN)
    passage_tokens = number("retriever", retriever_cfg, "avg_chunk_tokens", passage_tokens)

    # --- per query --------------------------------------------------------------------------
    spec: bool | RerankSpec = False
    if reranker is not None:
        try:
            name = _technique(reranker_cfg, "reranking")
            if name is None:
                spec = True  # no method named: the flat rate
            else:
                model = reranker_cfg.get("model")
                parameters = reranker_cfg.get("parameters")
                spec = RerankSpec(
                    method=name,
                    model=model if isinstance(model, str) else None,
                    parameters=parameters if isinstance(parameters, Mapping) else {},
                    candidates=depth,
                    passage_chars=passage_chars + (CONTEXT_CHARS_PER_CHUNK if contextual else 0),
                )
                rerank_cost(
                    spec,
                    utility_model=utility_model,
                    embedding_model=default_embedding_model or embedding_model,
                )
        except UnknownTechniqueError as exc:
            return unpriced(reranker, "UNKNOWN_TECHNIQUE", str(exc))
        except UnknownModelError as exc:
            return unpriced(reranker, "UNKNOWN_MODEL", str(exc))
    try:
        qry = query(
            kept,
            passage_tokens,
            embedding_model,
            spec,
            augmentation,
            llm_model,
            volume.queries_per_month,
            generate=generator is not None,
            utility_model=utility_model,
        )
    except UnknownModelError as exc:
        if exc.kind == "embedding":  # diversity's own embedding model
            return unpriced(reranker or embedder, "UNKNOWN_MODEL", str(exc))
        culprit = generator if generator is not None and exc.model == llm_model else retriever
        return unpriced(culprit or embedder, "UNKNOWN_MODEL", str(exc))
    if generator is None:
        notes.append("no generator node: generation is not priced")
    monthly = money(qry.per_query_cost * volume.queries_per_month)
    return GraphCost(
        status="ok",
        ingestion=ing,
        query=qry,
        monthly_query_cost=monthly,
        estimated_cost=money(ing.total_ingestion_cost + monthly),
        notes=notes,
        errors=[],
    )
