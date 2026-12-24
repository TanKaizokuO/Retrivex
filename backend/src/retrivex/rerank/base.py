"""The reranker contract: `Reranker.rerank(query, items, top_k) -> RerankResult`.

Scores go to `scores["rerank"]` (and `score`); the earlier `score` is kept as `scores["input"]` and
`rank` is rewritten (1-based). A failure is typed and never disguised: `RerankerUnavailable` (the
method cannot run here: missing extra, key or not built yet) and `RerankerFailed` (it ran and could
not rank). A reranker never invents positional scores to look successful: documents it could not
score are listed in `unscored_ids`, carry no `scores["rerank"]` and `status` is `partial`.
`degraded` means the method had nothing to rank by (no query term) and kept the input order.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

from retrivex.retrieval.base import RetrievedChunk

RerankStatus = Literal["ok", "partial", "degraded"]
# What `scores["rerank"]` means: a model score, a lexical (BM25) score, a 0-10 LLM grade, a
# rank-fusion score, cosine relevance, a position derived from an ordering, or no score at all.
ScoreKind = Literal[
    "model", "lexical", "llm_grade", "rank_fusion", "relevance", "positional", "none"
]
RERANK_STAGE = "rerank"
MAX_TOP_K = 100


class RerankerError(Exception):
    """Base of the typed reranker errors. `reason` is a stable machine-readable code."""

    status_code = 400

    def __init__(self, reason: str, message: str, **details: object) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.details = details


class RerankerInvalid(RerankerError):
    """The request is not valid: unknown method, bad parameters, a missing document text."""


class RerankerUnavailable(RerankerError):
    """The method exists but cannot run here (the `local` extra, a key, or not built yet)."""

    def __init__(self, message: str, *, cause: str, **details: object) -> None:
        super().__init__("reranker_unavailable", message, cause=cause, **details)
        self.cause = cause


class RerankerFailed(RerankerError):
    """The method ran and could not produce a ranking (model error, provider error)."""

    status_code = 502

    def __init__(self, message: str, *, cause: str, **details: object) -> None:
        super().__init__("reranker_failed", message, cause=cause, **details)
        self.cause = cause


@dataclass
class RerankUsage:
    """Model calls made by one rerank (zero for the lexical and rank-based methods)."""

    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float | None = 0.0  # None once any call had no price (never guessed)

    def add(self, prompt_tokens: int, completion_tokens: int, cost_usd: float | None) -> None:
        self.calls += 1
        self.prompt_tokens += prompt_tokens
        self.completion_tokens += completion_tokens
        self.cost_usd = (
            None if cost_usd is None or self.cost_usd is None else self.cost_usd + cost_usd
        )

    def merge(self, other: RerankUsage) -> None:
        self.calls += other.calls
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.cost_usd = (
            None
            if other.cost_usd is None or self.cost_usd is None
            else self.cost_usd + other.cost_usd
        )


@dataclass(frozen=True)
class StageReport:
    """One cascade stage. `skipped` means it could not run and its input was only truncated."""

    method: str
    keep: int
    status: Literal["ok", "partial", "degraded", "skipped"]
    implementation: str
    input_count: int
    output_count: int
    error: str | None = None


@dataclass(frozen=True)
class RerankResult:
    items: list[RetrievedChunk]
    implementation: str
    score_kind: ScoreKind
    status: RerankStatus = "ok"
    error: str | None = None  # why `status` is not ok
    provider: str = "retrivex"  # who computed the scores: retrivex, local, or the LLM / embedder
    model: str | None = None
    notes: tuple[str, ...] = ()
    unscored_ids: frozenset[uuid.UUID] = frozenset()
    stages: tuple[StageReport, ...] = ()
    usage: RerankUsage = field(default_factory=RerankUsage)


class Reranker(Protocol):
    name: str

    async def rerank(
        self, query: str, items: Sequence[RetrievedChunk], top_k: int
    ) -> RerankResult: ...


def check_top_k(top_k: int) -> None:
    if not 1 <= top_k <= MAX_TOP_K:
        raise RerankerInvalid("invalid_top_k", f"top_k must be 1-{MAX_TOP_K}", top_k=top_k)


def finish(
    ordered: Sequence[RetrievedChunk],
    scores: Mapping[uuid.UUID, float] | None,
    top_k: int,
    *,
    extra: Mapping[uuid.UUID, Mapping[str, float]] | None = None,
) -> list[RetrievedChunk]:
    """The first `top_k` of `ordered` with ranks rewritten and `scores` applied.

    A chunk with an entry in `scores` gets `score` and `scores["rerank"]` set (its old score is
    kept as `scores["input"]`); a chunk without one keeps its score and gets no `rerank` entry.
    """
    out: list[RetrievedChunk] = []
    for rank, item in enumerate(ordered[:top_k], start=1):
        merged = dict(item.scores)
        score = item.score
        if scores is not None and item.chunk_id in scores:
            merged["input"] = item.score
            score = scores[item.chunk_id]
            merged["rerank"] = score
        if extra is not None and item.chunk_id in extra:
            merged.update(extra[item.chunk_id])
        out.append(
            item.with_(score=score, scores=merged, rank=rank, stage=RERANK_STAGE, vector=None)
        )
    return out


def sort_by_score(
    items: Sequence[RetrievedChunk], scores: Mapping[uuid.UUID, float]
) -> list[RetrievedChunk]:
    """Scored items by descending score (ties keep input order), then unscored in input order."""
    scored = [(i, it) for i, it in enumerate(items) if it.chunk_id in scores]
    scored.sort(key=lambda pair: (-scores[pair[1].chunk_id], pair[0]))
    return [it for _, it in scored] + [it for it in items if it.chunk_id not in scores]


def model_calls(reranker: object, candidates: int) -> int:
    """Paid model calls `reranker` makes for `candidates` documents (0 for offline methods)."""
    count = getattr(reranker, "model_calls", None)
    return int(count(candidates)) if count is not None else 0
