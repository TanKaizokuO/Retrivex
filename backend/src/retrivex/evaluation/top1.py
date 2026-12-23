"""The top-1 score of a ranking on its own scale, for the figure reported on unanswerable questions.

`keyword`, `semantic` and `hybrid` return min-max normalised scores, so their top-1 score is
always 1.0 and says nothing about whether anything relevant was found. This reads the first
result's raw score instead: the reranker's own score when one ran, else its leg score (cosine for
the vector strategies, the keyword score for keyword search). A score that is only a rank (RRF, a
positional or rank-fusion reranker) has no such figure. Scales differ between kinds: compare
within one.
"""

from __future__ import annotations

from collections.abc import Sequence

from retrivex.retrieval.base import RetrievedChunk

# Reranker `score_kind`s whose scores say something about the pair itself.
SCORING_RERANKERS = frozenset({"model", "lexical", "llm_grade", "relevance"})
# Leg keys of `RetrievedChunk.scores`, the preferred first, with the name of their scale.
_LEGS = (("sentence", "cosine"), ("vector", "cosine"), ("keyword", "keyword"))


def raw_top1(
    ranking: Sequence[RetrievedChunk], rerank_kind: str | None = None
) -> tuple[float | None, str | None]:
    """(score, scale) of the first result. `rerank_kind` is the `score_kind` of the reranker that
    produced `ranking`, None without one. The leg is the preferred one any result carries, so the
    scale is the same for every question; (None, None) when the first result has no score on it,
    or when a score cannot mean anything; (0.0, None) when nothing was retrieved."""
    if rerank_kind is not None and rerank_kind not in SCORING_RERANKERS:
        return None, None
    if not ranking:
        return 0.0, None
    if rerank_kind is not None:
        value = ranking[0].scores.get("rerank")
        return (None, None) if value is None else (value, f"rerank:{rerank_kind}")
    if any("rrf" in c.scores for c in ranking):
        return None, None
    for key, scale in _LEGS:
        if any(key in c.scores for c in ranking):
            value = ranking[0].scores.get(key)
            return (None, None) if value is None else (value, scale)
    # No leg was recorded, so nothing was normalised: the score is the raw one.
    return ranking[0].score, None
