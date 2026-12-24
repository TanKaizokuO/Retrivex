"""BM25 over the candidate list (F-RRK-06): the lexical reranker, also reported for `flashrank`.

Fixes of the spec's behaviour: document frequency counts tokens (not substrings), the average
length is computed once, and results are mapped by position, never by text equality (duplicate
passages each appear once). FlashRank's neural model is not a dependency; the name `flashrank` runs
this scorer and says so (`implementation: "bm25"`).
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence

import anyio.to_thread

from retrivex.rerank.base import RerankResult, check_top_k, finish, sort_by_score
from retrivex.retrieval.base import RetrievedChunk
from retrivex.retrieval.tokens import words

K1 = 1.5
B = 0.75
FLASHRANK_NOTE = (
    "FlashRank's neural model is not installed; the BM25 scorer was used (implementation 'bm25')."
)


def bm25_scores(query: str, texts: Sequence[str], *, k1: float = K1, b: float = B) -> list[float]:
    """BM25 of `query` against each text, with the corpus being the `texts` themselves.

    idf = ln((N - df + 0.5) / (df + 0.5) + 1); the score sums idf * tf * (k1 + 1) /
    (tf + k1 * (1 - b + b * dl / avgdl)) over the distinct query terms.
    """
    docs = [words(t) for t in texts]
    terms = list(dict.fromkeys(words(query)))
    n = len(docs)
    if n == 0 or not terms:
        return [0.0] * n
    avgdl = sum(len(d) for d in docs) / n
    counts = [Counter(d) for d in docs]
    df = {t: sum(1 for c in counts if t in c) for t in terms}
    idf = {t: math.log((n - df[t] + 0.5) / (df[t] + 0.5) + 1.0) for t in terms}
    scores: list[float] = []
    for doc, count in zip(docs, counts, strict=True):
        norm = 1.0 - b + (b * len(doc) / avgdl if avgdl > 0 else 0.0)
        total = 0.0
        for t in terms:
            tf = count.get(t, 0)
            if tf:
                total += idf[t] * tf * (k1 + 1.0) / (tf + k1 * norm)
        scores.append(total)
    return scores


class BM25Reranker:
    def __init__(self, *, name: str = "bm25", k1: float = K1, b: float = B) -> None:
        self.name = name
        self._k1 = k1
        self._b = b

    async def rerank(self, query: str, items: Sequence[RetrievedChunk], top_k: int) -> RerankResult:
        check_top_k(top_k)
        notes = (FLASHRANK_NOTE,) if self.name == "flashrank" else ()
        if not words(query):  # all zeros would look like a ranking
            return RerankResult(
                items=finish(items, None, top_k),
                implementation="bm25",
                score_kind="lexical",
                status="degraded",
                error="the query has no searchable terms: the order is unchanged",
                notes=notes,
                unscored_ids=frozenset(it.chunk_id for it in items[:top_k]),
            )
        texts = [it.ranking_text for it in items]
        raw = await anyio.to_thread.run_sync(
            lambda: bm25_scores(query, texts, k1=self._k1, b=self._b)
        )
        scores = {it.chunk_id: s for it, s in zip(items, raw, strict=True)}
        ordered = sort_by_score(items, scores)
        return RerankResult(
            items=finish(ordered, scores, top_k),
            implementation="bm25",
            score_kind="lexical",
            notes=notes,
        )
