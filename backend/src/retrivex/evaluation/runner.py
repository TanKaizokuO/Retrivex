"""Scoring of one evaluation item and aggregation over items (F-EVL-09, D20).

Pure: no database and no providers. Retrieval scores use the same span-based relevance and item
metrics as the benchmark sweep (`bench.sweep.item_metrics`, a chunk is relevant at 50% span
overlap), and the nDCG ideal is taken over every relevant chunk of the project's index, as there.
A run and a sweep cell give the same figures only when chunking, embedding model, retriever
parameters, candidate pool and ranking depth are the same too.

The ranking scored may be longer than what the pipeline returned: the caller ranks `SCORE_DEPTH`
results where that leaves the returned ones as they are (`ranking_extends`). A metric that looks
deeper than the ranking goes is omitted, never computed from fewer results.

An unanswerable item (no evidence, hence no span) has no retrieval scores; it reports the top-1
score so a threshold can be judged.
"""

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from retrivex.bench.golden import GoldenItem
from retrivex.bench.sweep import (
    MRR_K,
    NDCG_K,
    RECALL_K,
    item_metrics,
    ranking_labels,
    span_recall,
)
from retrivex.evaluation.metrics import average_precision
from retrivex.evaluation.top1 import raw_top1
from retrivex.retrieval.base import RetrievedChunk

K_VALUES = (1, 3, 5, 10)
SCORE_DEPTH = max(*K_VALUES, MRR_K, NDCG_K)
SCORE_DIGITS = 4
# Their candidate pool does not depend on how many results are asked for, up to `SCORE_DEPTH`.
_FIXED_POOL = ("semantic", "keyword", "hybrid", "metadata_filter")


@dataclass
class RetrievalScore:
    """`scores` are numeric means-ready values; `relevant_ranks` are the 1-based ranks of the
    relevant chunks in the final ranking; `info` is per-item context (never text)."""

    scores: dict[str, float] = field(default_factory=dict)
    relevant_ranks: list[int] = field(default_factory=list)
    info: dict[str, Any] = field(default_factory=dict)


def ranking_extends(base: str, augmentation: str | None, fetch_k: int) -> bool:
    """Whether asking retrieval for `SCORE_DEPTH` results instead of fewer keeps the fewer ones
    as the start of the ranking (`returned_count` says where they end). False for a strategy that
    would order them differently (multi-query fusion, sentence_window)."""
    if augmentation == "multi_query":
        return False
    if base == "mmr":
        return fetch_k >= 2 * SCORE_DEPTH  # it picks from max(fetch_k, 2 * top_k)
    if base == "ensemble":
        return fetch_k >= SCORE_DEPTH  # each child ranks max(top_k, fetch_k)
    return base == "parent_document" or base in _FIXED_POOL


def returned_count(base: str, ranking: list[RetrievedChunk], asked: int) -> int:
    """How many of a deeper `ranking` a request for `asked` results returns."""
    if base == "parent_document":  # it merges 2 * top_k hits, so it can return fewer
        ranks = [c.metadata["first_child_rank"] for c in ranking]
        return sum(rank <= 2 * asked for rank in ranks[:asked])
    return min(asked, len(ranking))


def score_retrieval(
    item: GoldenItem,
    ranking: Sequence[RetrievedChunk],
    names: Mapping[uuid.UUID, str],
    relevant_in_index: int,
    *,
    rerank_kind: str | None = None,
    returned: int | None = None,
    depth: int | None = None,
) -> RetrievalScore:
    """Retrieval scores of one item over `ranking` (best first).

    The pipeline returned the first `returned` of it (all when None): `relevant_ranks` and
    `context_precision` are over those. The @k scores read the whole ranking, which was asked to
    hold `depth` results; those deeper than `depth` are omitted (none when None).
    """
    top1, scale = raw_top1(ranking, rerank_kind)
    if not item.answerable:
        info: dict[str, Any] = {"answerable": False, "top1_score": top1}
        if scale is not None:
            info["top1_score_scale"] = scale
        return RetrievalScore(info=info)
    if not item.spans:
        return RetrievalScore(
            info={
                "answerable": True,
                "retrieval": "skipped",
                "reason": "the evidence quotes were not found in the project's documents",
                "top1_score": top1,
            }
        )
    labels = ranking_labels(ranking, names, item.spans)
    scores = item_metrics(labels, relevant_in_index, K_VALUES)
    scores[f"recall@{RECALL_K}"] = span_recall(ranking, names, item.spans, RECALL_K)
    if depth is not None:
        scores = {k: v for k, v in scores.items() if int(k.partition("@")[2]) <= depth}
    shown = labels[:returned]
    scores["context_precision"] = average_precision(shown)
    info = {
        "answerable": True,
        "top1_score": top1,
        "relevant_chunks_in_index": relevant_in_index,
        "reachable": relevant_in_index > 0,
    }
    if depth is not None:
        info["ranked_depth"] = depth
    return RetrievalScore(
        scores={k: round(v, SCORE_DIGITS) for k, v in scores.items()},
        relevant_ranks=[rank for rank, hit in enumerate(shown, start=1) if hit],
        info=info,
    )


def aggregate(rows: Iterable[Mapping[str, float]]) -> dict[str, float]:
    """Mean of every score over the rows that have it (an item without a score is not a zero)."""
    sums: dict[str, float] = {}
    counts: dict[str, int] = {}
    for row in rows:
        for name, value in row.items():
            sums[name] = sums.get(name, 0.0) + value
            counts[name] = counts.get(name, 0) + 1
    return {name: round(sums[name] / counts[name], SCORE_DIGITS) for name in sorted(sums)}


def delta(primary: Mapping[str, float], comparison: Mapping[str, float]) -> dict[str, float]:
    """Comparison minus primary for the scores both sides have."""
    return {
        name: round(comparison[name] - primary[name], SCORE_DIGITS)
        for name in sorted(primary.keys() & comparison.keys())
    }
