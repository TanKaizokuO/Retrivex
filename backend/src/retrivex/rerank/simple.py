"""Rank-based rerankers (F-RRK-02, 10, 11, 12): RRF, lost-in-the-middle, diversity (MMR) and the
contextual wrapper. None of them calls a language model."""

from __future__ import annotations

import dataclasses
import math
import uuid
from collections.abc import Sequence

import numpy as np

from retrivex.chunking.context_text import one_line
from retrivex.cost.pricing import CHARS_PER_TOKEN
from retrivex.providers.embeddings.base import Embedder
from retrivex.providers.errors import ProviderError
from retrivex.providers.metering import is_paid
from retrivex.rerank.base import (
    Reranker,
    RerankerFailed,
    RerankerInvalid,
    RerankResult,
    RerankUsage,
    check_top_k,
    finish,
    model_calls,
)
from retrivex.retrieval.base import RRF_K, RetrievedChunk
from retrivex.retrieval.ensemble import rrf_fuse

DEFAULT_MMR_LAMBDA = 0.7
DEFAULT_CONTEXT_KEYS = ("source", "title", "section", "page", "author", "date")
# Chunk metadata written by the chunkers and the ingest step, tried when a key has no value.
_KEY_FALLBACKS: dict[str, tuple[str, ...]] = {
    "source": ("filename", "original_filename"),
    "section": ("heading_path",),
}


def rrf_scores(count: int, k: int = RRF_K) -> list[float]:
    """1 / (k + position) for positions 1..count (the first item scores 1/61 with k = 60)."""
    return [1.0 / (k + position) for position in range(1, count + 1)]


class RRFReranker:
    """Scores one ranked list by position only; the scores of the input are ignored."""

    name = "rrf"

    def __init__(self, k: int = RRF_K) -> None:
        self._k = k

    async def rerank(self, query: str, items: Sequence[RetrievedChunk], top_k: int) -> RerankResult:
        check_top_k(top_k)
        scores = dict(
            zip((it.chunk_id for it in items), rrf_scores(len(items), self._k), strict=True)
        )
        return RerankResult(
            items=finish(list(items), scores, top_k),
            implementation="rrf",
            score_kind="rank_fusion",
        )


def fuse(
    lists: Sequence[Sequence[RetrievedChunk]], *, k: int = RRF_K, top_k: int = 5
) -> list[RetrievedChunk]:
    """Several ranked lists fused by chunk id; the scores of one chunk are summed across lists and
    it appears once (`scores["rerank"]` equals `score`)."""
    fused = rrf_fuse(lists, k=k, top_k=top_k, stage="rerank")
    return [c.with_(scores={**c.scores, "rerank": c.score}) for c in fused]


def lost_in_middle_order(count: int) -> list[int]:
    """Positions 0..count-1 as [0, 2, 4, ..., then the odd ones descending]: the strongest items
    end up at the start and the end. Two or fewer items are unchanged."""
    if count <= 2:
        return list(range(count))
    return list(range(0, count, 2)) + list(range(1, count, 2))[::-1]


class LostInMiddleReranker:
    name = "lost_in_middle"

    def __init__(self, pre_reranker: Reranker | None = None) -> None:
        self._pre = pre_reranker

    def model_calls(self, candidates: int) -> int:
        return model_calls(self._pre, candidates)

    async def rerank(self, query: str, items: Sequence[RetrievedChunk], top_k: int) -> RerankResult:
        check_top_k(top_k)
        if self._pre is not None:
            pre = await self._pre.rerank(query, items, top_k)
            base = pre.items
        else:
            pre = None
            base = list(items[:top_k])
        order = lost_in_middle_order(len(base))
        reordered = [base[i] for i in order]
        out = [
            it.with_(rank=rank, stage="rerank", vector=None)
            for rank, it in enumerate(reordered, start=1)
        ]
        if pre is None:
            return RerankResult(items=out, implementation="lost_in_middle", score_kind="none")
        return dataclasses.replace(
            pre,
            items=out,
            implementation=f"lost_in_middle({pre.implementation})",
        )


def mmr_select(
    relevance: Sequence[float], similarity: np.ndarray, lambda_param: float, k: int
) -> list[int]:
    """Greedy maximal marginal relevance. First pick: the most relevant (ties: the first). Then
    argmax of lambda * relevance - (1 - lambda) * max similarity to the already selected."""
    n = len(relevance)
    selected: list[int] = []
    remaining = list(range(n))
    while remaining and len(selected) < k:
        best_index = remaining[0]
        best_value = -math.inf
        for i in remaining:
            redundancy = max((float(similarity[i, j]) for j in selected), default=0.0)
            value = lambda_param * relevance[i] - (1.0 - lambda_param) * redundancy
            if value > best_value:
                best_index, best_value = i, value
        selected.append(best_index)
        remaining.remove(best_index)
    return selected


def _unit_rows(vectors: Sequence[Sequence[float]]) -> np.ndarray:
    matrix = np.asarray(vectors, dtype=np.float64)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0.0] = 1.0  # a zero vector stays zero: similarity 0, never NaN
    return np.asarray(matrix / norms)


class DiversityReranker:
    """MMR over embeddings. `scores["rerank"]` is the raw relevance (cosine to the query);
    `scores["mmr_rank"]` is the selection position (spec: the optimised value is not exposed)."""

    name = "diversity"

    def __init__(self, embedder: Embedder, lambda_param: float = DEFAULT_MMR_LAMBDA) -> None:
        if not 0.0 <= lambda_param <= 1.0:
            raise RerankerInvalid(
                "invalid_parameters",
                "lambda_param must be between 0 and 1",
                lambda_param=lambda_param,
            )
        self._embedder = embedder
        self._lambda = lambda_param

    def model_calls(self, candidates: int) -> int:
        return 2 if candidates and is_paid(self._embedder.provider) else 0

    async def rerank(self, query: str, items: Sequence[RetrievedChunk], top_k: int) -> RerankResult:
        check_top_k(top_k)
        if not items:
            return RerankResult(
                items=[],
                implementation="diversity",
                score_kind="relevance",
                provider=self._embedder.provider,
                model=self._embedder.model_id,
            )
        try:
            query_vec = await self._embedder.embed_query(query)
            doc_vecs = await self._embedder.embed_documents([it.ranking_text for it in items])
        except ProviderError as exc:
            raise RerankerFailed(
                f"The embedding model failed ({exc.reason}); nothing was ranked",
                cause=exc.reason,
                provider=exc.provider,
            ) from exc
        docs = _unit_rows(doc_vecs)
        query_unit = _unit_rows([query_vec])[0]
        relevance = [float(x) for x in docs @ query_unit]
        similarity = docs @ docs.T
        picked = mmr_select(relevance, similarity, self._lambda, top_k)
        scores = {items[i].chunk_id: relevance[i] for i in picked}
        extra = {
            items[i].chunk_id: {"mmr_rank": float(pos)} for pos, i in enumerate(picked, start=1)
        }
        return RerankResult(
            items=finish([items[i] for i in picked], scores, top_k, extra=extra),
            implementation="diversity",
            score_kind="relevance",
            provider=self._embedder.provider,
            model=self._embedder.model_id,
            usage=self._usage(query, [it.ranking_text for it in items]),
        )

    def _usage(self, query: str, documents: Sequence[str]) -> RerankUsage:
        """The two embedding requests of a paid model. The embedder reports no usage, so tokens
        are estimated (4 characters each); a local model costs nothing."""
        if not is_paid(self._embedder.provider):
            return RerankUsage()
        tokens = sum(math.ceil(len(t) / CHARS_PER_TOKEN) for t in [query, *documents])
        cost = tokens * self._embedder.price_per_million_tokens / 1_000_000
        return RerankUsage(calls=2, prompt_tokens=tokens, cost_usd=cost)


def context_prefix(chunk: RetrievedChunk, keys: Sequence[str]) -> str:
    """`[source: x | title: y]` from the chunk metadata (null metadata is empty), in key order."""
    metadata = chunk.metadata if isinstance(chunk.metadata, dict) else {}
    parts: list[str] = []
    for key in keys:
        value = metadata.get(key)
        for alias in _KEY_FALLBACKS.get(key, ()):
            if value in (None, "", []):
                value = metadata.get(alias)
        if isinstance(value, list):
            value = " > ".join(str(v) for v in value)
        if value is None or value == "":
            continue
        parts.append(f"{key}: {one_line(str(value))}")
    return f"[{' | '.join(parts)}]" if parts else ""


class ContextualReranker:
    """Prefixes each text with its source metadata for the base reranker, then restores the text."""

    name = "contextual"

    def __init__(self, base: Reranker, metadata_keys: Sequence[str] = DEFAULT_CONTEXT_KEYS) -> None:
        self._base = base
        self._keys = tuple(metadata_keys)

    def model_calls(self, candidates: int) -> int:
        return model_calls(self._base, candidates)

    async def rerank(self, query: str, items: Sequence[RetrievedChunk], top_k: int) -> RerankResult:
        check_top_k(top_k)
        originals: dict[uuid.UUID, RetrievedChunk] = {it.chunk_id: it for it in items}
        prefixed: list[RetrievedChunk] = []
        for it in items:
            prefix = context_prefix(it, self._keys)
            text = it.ranking_text
            prefixed.append(it.with_(text=f"{prefix}\n{text}" if prefix else text, index_text=None))
        result = await self._base.rerank(query, prefixed, top_k)
        restored = [
            originals[it.chunk_id].with_(
                score=it.score, scores=it.scores, rank=it.rank, stage=it.stage, vector=None
            )
            for it in result.items
        ]
        return dataclasses.replace(
            result, items=restored, implementation=f"contextual({result.implementation})"
        )
