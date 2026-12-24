"""Retrieval strategies, written only against `SearchBackend` (decision D18).

semantic, keyword, hybrid, mmr, parent_document and metadata_filter. Each takes a backend and a
`RetrievalRequest` and returns a `RetrievalResult`. Degraded paths (no query embedding, a leg that
cannot run) are reported in `status` / `notes`, never hidden.

Score notes: `semantic`, `keyword`, `hybrid` and `metadata_filter` search a candidate pool that
does not shrink with `top_k` (`base.candidate_pool`). `semantic`, `keyword` and `hybrid` return
min-max normalised scores (spec F-RET-01..03: a leg whose scores are all equal normalises to 1);
`mmr` returns the raw query cosine similarity in MMR selection order; `parent_document` scores
each parent by its best child's raw cosine.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from typing import Literal

import numpy as np

from retrivex.retrieval.base import (
    RetrievalFilters,
    RetrievalRequest,
    RetrievalResult,
    RetrievedChunk,
    SearchBackend,
    candidate_pool,
    is_zero_vector,
    window_index_text,
)
from retrivex.retrieval.tokens import has_search_terms

Strategy = Callable[[SearchBackend, RetrievalRequest], Awaitable[RetrievalResult]]

NO_VECTOR_NOTE = "no query embedding: the vector leg did not run"
ZERO_VECTOR_NOTE = "query embedding has zero norm: the vector leg did not run"
NO_TERMS_NOTE = "query has no searchable terms: the keyword leg did not run"
MAX_NEIGHBOURS_PER_SIDE = 20


def normalise_minmax(scores: Sequence[float]) -> list[float]:
    """Min-max to [0, 1]. All-equal scores (and a single score) normalise to 1."""
    if not scores:
        return []
    low, high = min(scores), max(scores)
    if high == low:
        return [1.0] * len(scores)
    span = high - low
    return [(s - low) / span for s in scores]


def _rank(chunks: list[RetrievedChunk], stage: str) -> list[RetrievedChunk]:
    return [c.with_(rank=i, stage=stage, vector=None) for i, c in enumerate(chunks, start=1)]


def _vector_usable(request: RetrievalRequest) -> tuple[bool, str | None]:
    if not request.has_vector:
        return False, NO_VECTOR_NOTE
    assert request.query_vector is not None
    if is_zero_vector(request.query_vector):
        return False, ZERO_VECTOR_NOTE
    return True, None


async def _fused(
    backend: SearchBackend,
    request: RetrievalRequest,
    *,
    alpha: float,
    stage: str,
    filters: RetrievalFilters | None,
) -> RetrievalResult:
    """The hybrid retriever (F-RET-03). alpha 1 is semantic, alpha 0 is keyword. Each leg
    fetches `candidate_pool(top_k, fetch_k)` chunks and is min-max normalised over them."""
    pool = candidate_pool(request.top_k, request.fetch_k)
    notes: list[str] = []
    legs: list[str] = []
    vector_hits: list[RetrievedChunk] = []
    keyword_hits: list[RetrievedChunk] = []
    if alpha > 0.0:
        usable, note = _vector_usable(request)
        if usable:
            assert request.query_vector is not None
            vector_hits = await backend.vector_search(request.query_vector, pool, filters)
            legs.append("vector")
        elif note is not None:
            notes.append(note)
    if alpha < 1.0:
        if has_search_terms(request.query):
            keyword_hits = await backend.keyword_search(request.query, pool, filters)
            legs.append("keyword")
        else:
            notes.append(NO_TERMS_NOTE)

    merged: dict[uuid.UUID, RetrievedChunk] = {}
    for hits, leg in ((vector_hits, "vector"), (keyword_hits, "keyword")):
        norm = normalise_minmax([h.score for h in hits])
        for hit, n in zip(hits, norm, strict=True):
            base = merged.get(hit.chunk_id, hit.with_(scores={}, score=0.0))
            scores = {**base.scores, leg: hit.score, f"{leg}_norm": n}
            merged[hit.chunk_id] = base.with_(scores=scores)
    combined: list[RetrievedChunk] = []
    for chunk in merged.values():
        score = alpha * chunk.scores.get("vector_norm", 0.0) + (1.0 - alpha) * chunk.scores.get(
            "keyword_norm", 0.0
        )
        combined.append(chunk.with_(score=score))
    combined.sort(key=lambda c: (-c.score, c.tie_key))
    wanted = {"vector"} if alpha >= 1.0 else {"keyword"} if alpha <= 0.0 else {"vector", "keyword"}
    status: Literal["ok", "degraded"] = "ok" if wanted <= set(legs) else "degraded"
    return RetrievalResult(
        chunks=_rank(combined[: request.top_k], stage),
        strategy=stage,
        status=status,
        notes=tuple(notes),
        legs=tuple(legs),
    )


async def semantic(backend: SearchBackend, request: RetrievalRequest) -> RetrievalResult:
    """Vector-only search (F-RET-01). No embedding gives an empty, degraded result, not an error."""
    return await _fused(
        backend,
        request,
        alpha=1.0,
        stage="semantic",
        filters=request.filters,
    )


async def keyword(backend: SearchBackend, request: RetrievalRequest) -> RetrievalResult:
    """Full-text search (F-RET-02). Punctuation is plain text; no terms gives []."""
    return await _fused(
        backend,
        request,
        alpha=0.0,
        stage="keyword",
        filters=request.filters,
    )


async def hybrid(backend: SearchBackend, request: RetrievalRequest) -> RetrievalResult:
    """alpha * normalised vector + (1 - alpha) * normalised keyword (F-RET-03)."""
    return await _fused(
        backend,
        request,
        alpha=request.alpha,
        stage="hybrid",
        filters=request.filters,
    )


async def metadata_filter(backend: SearchBackend, request: RetrievalRequest) -> RetrievalResult:
    """Hybrid retrieval whose filters are applied before ranking (F-RET-09), over the same
    candidate pool: without filters it equals hybrid."""
    result = await _fused(
        backend,
        request,
        alpha=request.alpha,
        stage="metadata_filter",
        filters=request.filters,
    )
    if request.filters is None or request.filters.is_empty:
        return replace(result, notes=(*result.notes, "no filters given: behaves as hybrid"))
    return result


def _unit_rows(vectors: Sequence[Sequence[float]]) -> np.ndarray:
    matrix = np.asarray(vectors, dtype=np.float64)
    norms = np.linalg.norm(matrix, axis=1)
    return np.divide(matrix, norms[:, None], out=np.zeros_like(matrix), where=norms[:, None] > 0)


def mmr_order(
    query_sims: Sequence[float], unit_vectors: np.ndarray, top_k: int, lambda_mult: float
) -> list[int]:
    """Indices of the MMR selection (F-RET-04). First pick is the most query-similar; each next
    pick maximises `lambda * sim_to_query - (1 - lambda) * max_sim_to_selected`. Zero vectors
    have zero similarity to everything (no division by a zero norm)."""
    n = len(query_sims)
    if n == 0:
        return []
    pairwise = unit_vectors @ unit_vectors.T
    selected = [int(np.argmax(query_sims))]  # argmax keeps the first of equal maxima
    remaining = [i for i in range(n) if i != selected[0]]
    while remaining and len(selected) < top_k:
        best_i, best_value = remaining[0], -math.inf
        for i in remaining:
            value = lambda_mult * query_sims[i] - (1.0 - lambda_mult) * float(
                max(pairwise[i, j] for j in selected)
            )
            if value > best_value:
                best_i, best_value = i, value
        selected.append(best_i)
        remaining.remove(best_i)
    return selected


async def mmr(backend: SearchBackend, request: RetrievalRequest) -> RetrievalResult:
    """Maximal marginal relevance over the `max(fetch_k, 2 * top_k)` most similar chunks
    (F-RET-04). With no more candidates than results it could only return the semantic set."""
    usable, note = _vector_usable(request)
    if not usable:
        return RetrievalResult([], "mmr", "degraded", (note or NO_VECTOR_NOTE,))
    assert request.query_vector is not None
    pool = max(request.fetch_k, 2 * request.top_k)
    candidates = [
        c
        for c in await backend.vector_search(
            request.query_vector, pool, request.filters, with_vectors=True
        )
        if c.vector is not None
    ]
    if not candidates:
        return RetrievalResult([], "mmr", "ok", (), ("vector",))
    order = mmr_order(
        [c.score for c in candidates],
        _unit_rows([c.vector for c in candidates if c.vector is not None]),
        request.top_k,
        request.mmr_lambda,
    )
    picked = [candidates[i] for i in order]
    # `score` stays the raw query similarity; `mmr` records the value at the time of selection.
    chosen = [c.with_(scores={**c.scores, "mmr_lambda": request.mmr_lambda}) for c in picked]
    return RetrievalResult(_rank(chosen, "mmr"), "mmr", "ok", (), ("vector",))


def _merge_window(window: list[RetrievedChunk]) -> tuple[str, int, int]:
    """Text of a run of chunks of one document. Chunks overlap, so the overlapping prefix of
    each next chunk is dropped using the character offsets (chunk text is the exact source
    slice); a gap between chunks is joined with a blank line."""
    text = window[0].text
    end = window[0].end_char
    for chunk in window[1:]:
        exact = len(chunk.text) == chunk.end_char - chunk.start_char
        if chunk.start_char <= end and exact:
            if chunk.end_char > end:
                text += chunk.text[end - chunk.start_char :]
                end = chunk.end_char
        else:
            text += "\n\n" + chunk.text
            end = max(end, chunk.end_char)
    return text, window[0].start_char, end


async def _expand_parent(
    backend: SearchBackend, hit: RetrievedChunk, parent_size: int
) -> list[RetrievedChunk]:
    """The hit plus neighbours (nearest first, previous before next) while the window's character
    span stays within `parent_size`. A hit larger than `parent_size` is its own parent."""
    span = max(hit.end_char - hit.start_char, 1)
    per_side = min(MAX_NEIGHBOURS_PER_SIDE, max(1, math.ceil(parent_size / span)))
    near = await backend.neighbors(hit.chunk_id, per_side, per_side)
    ordered = sorted(near, key=lambda c: c.start_char)
    before = [c for c in ordered if c.start_char < hit.start_char][::-1]
    after = [c for c in ordered if c.start_char >= hit.start_char]
    window = [hit]
    low, high = hit.start_char, hit.end_char
    while before or after:
        took = False
        for side in (before, after):
            if not side:
                continue
            cand = side[0]
            new_low, new_high = min(low, cand.start_char), max(high, cand.end_char)
            if new_high - new_low > parent_size:
                side.clear()  # farther chunks on this side only make the window larger
                continue
            side.pop(0)
            window.append(cand)
            low, high = new_low, new_high
            took = True
        if not took:
            break
    window.sort(key=lambda c: c.start_char)
    return window


async def parent_span(
    backend: SearchBackend, chunk: RetrievedChunk, parent_size: int
) -> tuple[int, int]:
    """The character range of the parent window `parent_document` would return for `chunk`."""
    _, start, end = _merge_window(await _expand_parent(backend, chunk, parent_size))
    return start, end


async def parent_document(backend: SearchBackend, request: RetrievalRequest) -> RetrievalResult:
    """Small-to-big (F-RET-05, decision D19): vector-search small chunks, then return each hit
    expanded to a parent window of neighbouring chunks of the same document, up to
    `parent_size` characters. Overlapping parents are merged into the higher-scored one."""
    usable, note = _vector_usable(request)
    if not usable:
        return RetrievalResult([], "parent_document", "degraded", (note or NO_VECTOR_NOTE,))
    assert request.query_vector is not None
    hits = await backend.vector_search(request.query_vector, 2 * request.top_k, request.filters)
    parents: list[RetrievedChunk] = []
    spans: list[tuple[uuid.UUID, int, int]] = []
    for position, hit in enumerate(hits, start=1):  # best child first
        if len(parents) >= request.top_k:
            break
        window = await _expand_parent(backend, hit, request.parent_size)
        text, start, end = _merge_window(window)
        overlapping = next(
            (
                i
                for i, (doc, s, e) in enumerate(spans)
                if doc == hit.document_id and start < e and s < end
            ),
            None,
        )
        if overlapping is not None:
            kept = parents[overlapping]
            children = [*kept.metadata["child_chunk_ids"], str(hit.chunk_id)]
            parents[overlapping] = kept.with_(
                metadata={**kept.metadata, "child_chunk_ids": children}
            )
            continue
        spans.append((hit.document_id, start, end))
        parents.append(
            hit.with_(
                text=text,
                index_text=window_index_text(hit, text),
                start_char=start,
                end_char=end,
                metadata={
                    **hit.metadata,
                    "child_chunk_ids": [str(hit.chunk_id)],
                    "first_child_rank": position,
                    "window_chunk_ids": [str(c.chunk_id) for c in window],
                    "parent_expansion": "neighbours",
                },
                scores={**hit.scores, "child": hit.score},
            )
        )
    return RetrievalResult(
        _rank(parents, "parent_document"), "parent_document", "ok", (), ("vector",)
    )
