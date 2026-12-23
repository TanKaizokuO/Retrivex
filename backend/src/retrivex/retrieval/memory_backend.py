"""In-memory `SearchBackend`: numpy cosine similarity plus an own BM25 (k1 1.2, b 0.75).

Used by the benchmark harness and the exported app. Keyword scoring is BM25 over lower-cased
alphanumeric tokens with light suffix stripping. Like the Postgres backend it ranks chunks that
match any query term; Postgres ranks them by `ts_rank_cd`, which has no IDF, so the two agree on
behaviour, not on scores (decision D18; `retrivex bench parity` measures the difference).
"""

from __future__ import annotations

import math
import re
import uuid
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from retrivex.retrieval.base import (
    RetrievalFilters,
    RetrievedChunk,
    VectorShapeError,
    check_finite,
    is_zero_vector,
)

BM25_K1 = 1.2
BM25_B = 0.75

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_SUFFIXES = ("ing", "ed", "es", "s")
_STOPWORDS = frozenset(
    {
        *("a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "if", "in", "into"),
        *("is", "it", "no", "not", "of", "on", "or", "such", "that", "the", "their", "then"),
        *("there", "these", "they", "this", "to", "was", "will", "with"),
    }
)


def stem(token: str) -> str:
    for suffix in _SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            if suffix == "s" and token.endswith("ss"):
                return token
            return token[: -len(suffix)]
    return token


def tokenize(text: str) -> list[str]:
    """Lower-cased alphanumeric tokens, stop words dropped, light suffix stripping."""
    return [stem(t) for t in _TOKEN_RE.findall(text.lower()) if t not in _STOPWORDS]


@dataclass
class MemoryChunk:
    """One stored chunk. `vector` is None for chunks that were never embedded."""

    chunk_id: uuid.UUID
    project_id: uuid.UUID
    document_id: uuid.UUID
    chunk_index: int
    text: str
    start_char: int
    end_char: int
    vector: Sequence[float] | None = None
    embed_text: str | None = None  # contextual chunks are keyword-indexed with their context
    metadata: dict[str, Any] = field(default_factory=dict)
    file_type: str | None = None
    created_at: str | None = None  # ISO-8601


def _contains(haystack: Any, needle: Any) -> bool:
    """JSONB `@>` semantics: objects by key, arrays by element subset, scalars by equality."""
    if isinstance(needle, dict):
        return isinstance(haystack, dict) and all(
            k in haystack and _contains(haystack[k], v) for k, v in needle.items()
        )
    if isinstance(needle, list):
        return isinstance(haystack, list) and all(
            any(_contains(h, n) for h in haystack) for n in needle
        )
    return bool(haystack == needle)


def _effective_date(chunk: MemoryChunk) -> str | None:
    value = chunk.metadata.get("date") or chunk.metadata.get("created_at") or chunk.created_at
    return str(value) if value is not None else None


def matches(chunk: MemoryChunk, filters: RetrievalFilters | None) -> bool:
    if filters is None or filters.is_empty:
        return True
    if filters.document_ids and chunk.document_id not in filters.document_ids:
        return False
    if filters.file_type is not None and chunk.file_type != filters.file_type:
        return False
    if filters.metadata and not _contains(chunk.metadata, filters.metadata):
        return False
    if filters.min_chunk_size is not None and len(chunk.text) < filters.min_chunk_size:
        return False
    if filters.date_after is not None or filters.date_before is not None:
        date = _effective_date(chunk)
        if date is None:
            return False
        if filters.date_after is not None and date < filters.date_after:
            return False
        if filters.date_before is not None and date > filters.date_before:
            return False
    return True


class MemorySearchBackend:
    """A `SearchBackend` over chunk objects held in memory, scoped to one project."""

    def __init__(
        self,
        chunks: Iterable[MemoryChunk],
        project_id: uuid.UUID,
        documents: Mapping[uuid.UUID, str] | None = None,
    ) -> None:
        self.project_id = project_id
        self._documents = dict(documents or {})  # document id -> full text (sentence_window)
        self._chunks = sorted(
            (c for c in chunks if c.project_id == project_id),
            key=lambda c: (str(c.document_id), c.chunk_index),
        )
        self._by_id = {c.chunk_id: c for c in self._chunks}
        embedded = [c for c in self._chunks if c.vector is not None]
        self._dim = len(embedded[0].vector) if embedded and embedded[0].vector is not None else 0
        self._embedded = embedded
        self._matrix = (
            np.asarray([c.vector for c in embedded], dtype=np.float64)
            if embedded
            else np.zeros((0, 0))
        )
        norms = np.linalg.norm(self._matrix, axis=1) if embedded else np.zeros(0)
        self._unit = np.divide(
            self._matrix,
            norms[:, None],
            out=np.zeros_like(self._matrix),
            where=norms[:, None] > 0,
        )
        self._build_bm25()

    # --- BM25 index over the same text the Postgres `tsv` indexes -------------------------------

    def _build_bm25(self) -> None:
        self._tf: list[Counter[str]] = []
        self._lengths: list[int] = []
        df: Counter[str] = Counter()
        for chunk in self._chunks:
            tokens = tokenize(chunk.embed_text or chunk.text)
            counts = Counter(tokens)
            self._tf.append(counts)
            self._lengths.append(len(tokens))
            df.update(counts.keys())
        n = len(self._chunks)
        self._avg_len = (sum(self._lengths) / n) if n else 0.0
        self._idf = {t: math.log(1.0 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}

    def bm25_scores(self, query: str) -> list[float]:
        """BM25 of every chunk (in storage order) for the query terms."""
        terms = list(dict.fromkeys(tokenize(query)))
        out: list[float] = []
        for tf, length in zip(self._tf, self._lengths, strict=True):
            score = 0.0
            for term in terms:
                f = tf.get(term, 0)
                if f == 0:
                    continue
                norm = 1.0 - BM25_B + BM25_B * (length / self._avg_len if self._avg_len else 0.0)
                score += self._idf[term] * f * (BM25_K1 + 1.0) / (f + BM25_K1 * norm)
            out.append(score)
        return out

    # --- SearchBackend --------------------------------------------------------------------------

    def _record(
        self, chunk: MemoryChunk, score: float, scores: dict[str, float], vector: bool = False
    ) -> RetrievedChunk:
        return RetrievedChunk(
            chunk_id=chunk.chunk_id,
            document_id=chunk.document_id,
            text=chunk.text,
            start_char=chunk.start_char,
            end_char=chunk.end_char,
            metadata=dict(chunk.metadata),
            score=score,
            scores=scores,
            vector=tuple(float(v) for v in chunk.vector)
            if vector and chunk.vector is not None
            else None,
            index_text=chunk.embed_text,
        )

    async def vector_search(
        self,
        vector: Sequence[float],
        k: int,
        filters: RetrievalFilters | None = None,
        *,
        with_vectors: bool = False,
    ) -> list[RetrievedChunk]:
        if not self._embedded or k < 1:
            return []
        if len(vector) != self._dim:
            raise VectorShapeError(len(vector), self._dim)
        check_finite(vector)
        if is_zero_vector(vector):
            return []
        q = np.asarray(vector, dtype=np.float64)
        sims = self._unit @ (q / np.linalg.norm(q))
        candidates = [
            (float(sims[i]), chunk)
            for i, chunk in enumerate(self._embedded)
            if matches(chunk, filters)
        ]
        candidates.sort(key=lambda sc: (-sc[0], sc[1].chunk_id.int))
        return [
            self._record(chunk, score, {"vector": score}, with_vectors)
            for score, chunk in candidates[:k]
        ]

    async def keyword_search(
        self, query: str, k: int, filters: RetrievalFilters | None = None
    ) -> list[RetrievedChunk]:
        if k < 1 or not tokenize(query):
            return []
        scored = [
            (score, chunk)
            for score, chunk in zip(self.bm25_scores(query), self._chunks, strict=True)
            if score > 0.0 and matches(chunk, filters)
        ]
        scored.sort(key=lambda sc: (-sc[0], sc[1].chunk_id.int))
        return [self._record(c, s, {"keyword": s}) for s, c in scored[:k]]

    async def get_chunks(self, ids: Sequence[uuid.UUID]) -> list[RetrievedChunk]:
        return [self._record(c, 0.0, {}) for i in ids if (c := self._by_id.get(i)) is not None]

    async def neighbors(self, chunk_id: uuid.UUID, before: int, after: int) -> list[RetrievedChunk]:
        anchor = self._by_id.get(chunk_id)
        if anchor is None:
            return []
        low, high = anchor.chunk_index - max(before, 0), anchor.chunk_index + max(after, 0)
        near = [
            c
            for c in self._chunks
            if c.document_id == anchor.document_id
            and low <= c.chunk_index <= high
            and c.chunk_id != chunk_id
        ]
        near.sort(key=lambda c: c.chunk_index)
        return [self._record(c, 0.0, {}) for c in near]

    async def document_texts(self, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, str]:
        owned = {c.document_id for c in self._chunks}
        return {i: self._documents[i] for i in ids if i in owned and i in self._documents}
