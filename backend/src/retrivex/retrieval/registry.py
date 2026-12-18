"""The one strategy table every caller uses (F-RET-17, decision D9/D10).

All 17 spec registry keys are listed, plus the two base methods the query endpoint accepts
(`semantic`, `keyword`). Each entry says whether it can run now: `available`, `planned` (none at
present) or `deferred` (L1, advanced LLM retrievers). The LLM-based ones (`hyde`, `multi_query`,
`query_expansion`) need `RetrievalRequest.augmenter`; `sentence_window` uses `request.embed`.
Asking for anything that cannot run raises `RetrievalError` (HTTP 400): `strategy_unavailable`
for a known key, `strategy_unknown` for a name that is not in the table; nothing is silently
treated as semantic.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from retrivex.retrieval import augment, strategies
from retrivex.retrieval.base import RetrievalError
from retrivex.retrieval.ensemble import ensemble
from retrivex.retrieval.sentence_window import sentence_window
from retrivex.retrieval.strategies import Strategy

Status = Literal["available", "planned", "deferred"]

_DEFERRED = "Deferred (L1): advanced LLM retriever, not built in this release."


@dataclass(frozen=True)
class StrategyInfo:
    name: str
    label: str
    description: str
    status: Status
    reason: str | None = None
    needs_vector: bool = False
    needs_llm: bool = False
    in_guide: bool = True  # D9: the guide lists 17 keys + keyword (not the `semantic` method)

    @property
    def available(self) -> bool:
        return self.status == "available"


def _entry(
    name: str,
    label: str,
    description: str,
    *,
    status: Status = "available",
    reason: str | None = None,
    needs_vector: bool = False,
    needs_llm: bool = False,
    in_guide: bool = True,
) -> StrategyInfo:
    return StrategyInfo(name, label, description, status, reason, needs_vector, needs_llm, in_guide)


def _deferred(name: str, label: str, description: str) -> StrategyInfo:
    return _entry(name, label, description, status="deferred", reason=_DEFERRED, needs_llm=True)


INFOS: tuple[StrategyInfo, ...] = (
    _entry(
        "semantic",
        "Semantic",
        "Ranks chunks by embedding similarity to the query.",
        needs_vector=True,
        in_guide=False,
    ),
    _entry("keyword", "Keyword", "Ranks chunks by full-text match of the query words."),
    _entry(
        "hybrid",
        "Hybrid",
        "Weighted sum of normalised vector and keyword scores (alpha, default 0.7).",
        needs_vector=True,
    ),
    _entry(
        "mmr",
        "MMR",
        "Maximal marginal relevance: relevant but diverse chunks over the fetch_k best.",
        needs_vector=True,
    ),
    _entry(
        "parent_document",
        "Parent document",
        "Small-to-big: matches small chunks, returns the surrounding window of neighbours.",
        needs_vector=True,
    ),
    _entry(
        "metadata_filter",
        "Metadata filter",
        "Hybrid retrieval with metadata filters applied before ranking.",
        needs_vector=True,
    ),
    _entry(
        "hyde",
        "HyDE",
        "Searches with an LLM-written hypothetical answer.",
        needs_vector=True,
        needs_llm=True,
    ),
    _entry(
        "multi_query",
        "Multi-query",
        "Retrieves for LLM-written query variants and fuses them (RRF).",
        needs_vector=True,
        needs_llm=True,
    ),
    _entry(
        "query_expansion",
        "Query expansion",
        "Adds related terms to the query.",
        needs_vector=True,
        needs_llm=True,
    ),
    _entry(
        "sentence_window",
        "Sentence window",
        "Finds the best sentence of each hit and returns it with the sentences around it.",
        needs_vector=True,
    ),
    _entry(
        "ensemble",
        "Ensemble",
        "Reciprocal-rank fusion (k 60) over child strategies, run one after the other.",
        needs_vector=True,
    ),
    _deferred(
        "contextual_compression", "Contextual compression", "Compresses each hit to what matters."
    ),
    _deferred("self_query", "Self-query", "Derives metadata filters from the question."),
    _deferred("time_weighted", "Time-weighted", "Boosts recent chunks."),
    _deferred("sub_query", "Sub-query", "Splits a question into sub-questions."),
    _deferred("step_back", "Step-back", "Also retrieves for a more general question."),
    _deferred("adaptive", "Adaptive", "Chooses a strategy per question."),
    _deferred("corrective", "Corrective", "Grades results and retries with a better query."),
    _deferred("document_summary", "Document summary", "Finds documents first, then chunks."),
)

# Request method values accepted besides the keys (spec A.2: `vector` selects semantic).
ALIASES: dict[str, str] = {"vector": "semantic"}

_IMPLEMENTATIONS: dict[str, Strategy] = {
    "semantic": strategies.semantic,
    "keyword": strategies.keyword,
    "hybrid": strategies.hybrid,
    "mmr": strategies.mmr,
    "parent_document": strategies.parent_document,
    "metadata_filter": strategies.metadata_filter,
    "hyde": augment.hyde,
    "multi_query": augment.multi_query,
    "query_expansion": augment.query_expansion,
    "sentence_window": sentence_window,
    "ensemble": ensemble,
}

_BY_NAME = {info.name: info for info in INFOS}


def list_strategies() -> list[StrategyInfo]:
    """Every entry, in a stable order (available first, then planned, then deferred)."""
    return list(INFOS)


def resolve_name(name: str) -> str:
    key = name.strip().lower()
    return ALIASES.get(key, key)


def get_info(name: str) -> StrategyInfo:
    key = resolve_name(name)
    info = _BY_NAME.get(key)
    if info is None:
        raise RetrievalError(
            "strategy_unknown",
            f"Unknown retrieval strategy '{name}'",
            strategy=name,
            known=sorted(_BY_NAME),
        )
    return info


def get_strategy(name: str) -> Strategy:
    """The implementation for `name` (an alias is accepted). Raises `RetrievalError` for an
    unknown name or one that cannot run."""
    info = get_info(name)
    implementation = _IMPLEMENTATIONS.get(info.name)
    if not info.available or implementation is None:
        raise RetrievalError(
            "strategy_unavailable",
            f"Retrieval strategy '{info.name}' is not available: {info.reason}",
            strategy=info.name,
            status=info.status,
            reason_text=info.reason,
        )
    return implementation


def available_names() -> list[str]:
    return [info.name for info in INFOS if info.available]
