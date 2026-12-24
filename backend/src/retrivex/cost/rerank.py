"""Per-query price of a reranker, by method (F-CST-02, review A3-3). Pure: no FastAPI or DB imports.

Offline methods cost 0. The LLM rerankers cost their calls x tokens at the reranker's model (the
server's utility model when it names none), diversity costs its embeddings and a hosted rerank API
the flat per-search rate. The prompt sizes mirror `providers.llm.prompts` (a test compares them).
A method or parameter shape that cannot be priced raises `UnknownTechniqueError`, never 0.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from retrivex.cost.pricing import (
    CHARS_PER_TOKEN,
    RERANK_PRICE_PER_QUERY,
    chat_price,
    embedding_price,
)

OFFLINE_METHODS = frozenset({"none", "bm25", "flashrank", "rrf", "cross_encoder", "bge"})
METHOD_ALIASES = {
    "llm": "llm_pointwise",
    "listwise_llm": "llm_listwise",
    "pairwise_llm": "llm_pairwise",
}
DEFAULT_CANDIDATES = 20
QUERY_TOKENS = 30
POINTWISE_OVERHEAD_CHARS = 170  # system prompt and template
POINTWISE_MAX_CHARS = 2000  # of each document
POINTWISE_OUTPUT_TOKENS = 2  # one grade
LISTWISE_OVERHEAD_CHARS = 240
LISTWISE_MAX_CHARS = 1500  # of each passage
LISTWISE_NUMBER_CHARS = 6  # "[10] " and the newline
LISTWISE_OUTPUT_TOKENS = 4  # per passage in the reply
LISTWISE_WINDOW = 10
LISTWISE_STEP = 5
CONTEXT_PREFIX_CHARS = 100  # the metadata line the contextual wrapper puts before each text
DEFAULT_CASCADE: tuple[Mapping[str, Any], ...] = (
    {"method": "bm25", "keep": 20},
    {"method": "llm_pointwise", "keep": 5},
)
MAX_DEPTH = 3
MAX_STAGES = 6


class UnknownTechniqueError(ValueError):
    """A technique whose cost is not known. Reported as `unpriced`, never priced at zero."""

    def __init__(self, stage: str, name: str) -> None:
        super().__init__(f"the cost of {stage} technique {name[:60]!r} is unknown")
        self.stage = stage
        self.name = name[:60]


@dataclass(frozen=True)
class RerankSpec:
    """A reranker as it is configured, and what it is given to rank."""

    method: str
    model: str | None = None  # LLM rerankers: None means the server's utility model
    parameters: Mapping[str, Any] = field(default_factory=dict)
    candidates: int = DEFAULT_CANDIDATES
    passage_chars: int = 512


def normalize_method(name: str) -> str:
    key = name.strip().lower().replace(" ", "_").replace("-", "_")
    return METHOD_ALIASES.get(key, key)


def _int(value: Any, default: int) -> int:
    ok = isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 1_000
    return value if ok else default


def _chat_cost(model: str, input_tokens: float, output_tokens: float) -> float:
    price = chat_price(model)
    return (
        input_tokens * price.input_per_million + output_tokens * price.output_per_million
    ) / 1_000_000


def _nested(spec: RerankSpec, value: Any, default: str | None) -> RerankSpec | None:
    """A reranker named inside another one's parameters: a name or `{method, model, parameters}`."""
    if value is None:
        value = default
    if value is None:
        return None
    if isinstance(value, str):
        value = {"method": value}
    method = value.get("method") if isinstance(value, Mapping) else None
    if not isinstance(method, str):
        raise UnknownTechniqueError("reranking", str(value))
    parameters = value.get("parameters")
    model = value.get("model")
    return replace(
        spec,
        method=method,
        model=model if isinstance(model, str) else None,
        parameters=parameters if isinstance(parameters, Mapping) else {},
    )


def rerank_cost(
    spec: RerankSpec, *, utility_model: str, embedding_model: str, depth: int = 0
) -> float:
    """USD per query. `embedding_model` is what diversity embeds with when it names none."""
    method = normalize_method(spec.method)
    params = spec.parameters
    candidates = max(spec.candidates, 0)
    query_chars = QUERY_TOKENS * CHARS_PER_TOKEN

    def inner(nested: RerankSpec) -> float:
        return rerank_cost(
            nested,
            utility_model=utility_model,
            embedding_model=embedding_model,
            depth=depth + 1,
        )

    if depth > MAX_DEPTH:
        raise UnknownTechniqueError("reranking", method)
    if method in OFFLINE_METHODS:
        return 0.0
    if method == "cohere":
        return RERANK_PRICE_PER_QUERY
    if method == "llm_pointwise":
        chars = POINTWISE_OVERHEAD_CHARS + query_chars
        chars += min(spec.passage_chars, POINTWISE_MAX_CHARS)
        return candidates * _chat_cost(
            spec.model or utility_model, chars / CHARS_PER_TOKEN, POINTWISE_OUTPUT_TOKENS
        )
    if method == "llm_listwise":
        window = _int(params.get("window_size"), LISTWISE_WINDOW)
        step = _int(params.get("step_size"), LISTWISE_STEP)
        if not candidates:
            return 0.0
        calls = 1 if candidates <= window else math.ceil((candidates - window) / step) + 1
        shown = min(candidates, window)
        chars = LISTWISE_OVERHEAD_CHARS + query_chars
        chars += shown * (min(spec.passage_chars, LISTWISE_MAX_CHARS) + LISTWISE_NUMBER_CHARS)
        return calls * _chat_cost(
            spec.model or utility_model, chars / CHARS_PER_TOKEN, shown * LISTWISE_OUTPUT_TOKENS
        )
    if method == "diversity":
        model = params.get("embedding_model")
        model = model if isinstance(model, str) else embedding_model
        tokens = QUERY_TOKENS + candidates * spec.passage_chars / CHARS_PER_TOKEN
        return tokens * embedding_price(model) / 1_000_000
    if method == "lost_in_middle":
        pre = _nested(spec, params.get("pre_reranker"), None)
        return inner(pre) if pre is not None else 0.0
    if method == "contextual":
        base = _nested(spec, params.get("base"), "bm25")
        assert base is not None
        return inner(replace(base, passage_chars=spec.passage_chars + CONTEXT_PREFIX_CHARS))
    if method == "cascade":
        stages = params.get("stages") or DEFAULT_CASCADE
        if not isinstance(stages, list | tuple) or len(stages) > MAX_STAGES:
            raise UnknownTechniqueError("reranking", method)
        total = 0.0
        for stage in stages:
            nested = _nested(spec, stage, None)
            if nested is None:
                raise UnknownTechniqueError("reranking", method)
            total += inner(replace(nested, candidates=candidates))
            keep = stage.get("keep") if isinstance(stage, Mapping) else None
            candidates = min(candidates, _int(keep, candidates))
        return total
    raise UnknownTechniqueError("reranking", method)
