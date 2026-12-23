"""Scoring of one evaluation item and aggregation over items (F-EVL-09, D20).

Pure: no database and no providers. Retrieval scores use the same span-based relevance and item
metrics as the benchmark sweep (`bench.sweep.item_metrics`, a chunk is relevant at 50% span
overlap), so an evaluation of a project and a sweep over the same documents agree. The nDCG ideal
is taken over every relevant chunk of the project's index, as in the sweep.

An unanswerable item (no evidence, hence no span) has no retrieval scores; it reports the top-1
score so a threshold can be judged, and it is left out of the retrieval means.
"""

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from retrivex.bench.golden import GoldenItem
from retrivex.bench.sweep import RECALL_K, item_metrics, ranking_labels, span_recall
from retrivex.evaluation.metrics import average_precision
from retrivex.evaluation.top1 import raw_top1
from retrivex.retrieval.base import RetrievedChunk

K_VALUES = (1, 3, 5, 10)
SCORE_DIGITS = 4


@dataclass
class RetrievalScore:
    """`scores` are numeric means-ready values; `relevant_ranks` are the 1-based ranks of the
    relevant chunks in the final ranking; `info` is per-item context (never text)."""

    scores: dict[str, float] = field(default_factory=dict)
    relevant_ranks: list[int] = field(default_factory=list)
    info: dict[str, Any] = field(default_factory=dict)


def score_retrieval(
    item: GoldenItem,
    ranking: Sequence[RetrievedChunk],
    names: Mapping[uuid.UUID, str],
    relevant_in_index: int,
    *,
    rerank_kind: str | None = None,
) -> RetrievalScore:
    """Retrieval scores of one item over the final `ranking` (best first)."""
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
    scores["context_precision"] = average_precision(labels)
    return RetrievalScore(
        scores={k: round(v, SCORE_DIGITS) for k, v in scores.items()},
        relevant_ranks=[rank for rank, hit in enumerate(labels, start=1) if hit],
        info={
            "answerable": True,
            "top1_score": top1,
            "relevant_chunks_in_index": relevant_in_index,
            "reachable": relevant_in_index > 0,
        },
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
