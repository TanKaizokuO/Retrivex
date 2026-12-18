"""Shared retrieval types: the chunk record, the request, filters and the `SearchBackend` protocol.

Pure logic: no FastAPI and no database imports. Two backends implement `SearchBackend`: Postgres
(`pg_backend`, the product) and in-memory (`memory_backend`, benchmark and exported app).

Score contract: `RetrievedChunk.score` is the strategy's final score; `scores` keeps the raw and
normalised legs (`vector`, `keyword`, `vector_norm`, `keyword_norm`, `mmr`). `rank` is 1-based.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Protocol

# One source of defaults (BUILD_PLAN 4.3; spec Appendix A.2).
DEFAULT_TOP_K = 5
DEFAULT_FETCH_K = 20
DEFAULT_ALPHA = 0.7
DEFAULT_MMR_LAMBDA = 0.5
DEFAULT_PARENT_SIZE = 2000
MAX_TOP_K = 100
MAX_FETCH_K = 200
RRF_K = 60


class RetrievalError(ValueError):
    """A request the retrieval core refuses. `reason` is a stable machine-readable code."""

    def __init__(self, reason: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.details = details


class VectorShapeError(RetrievalError):
    """The query vector does not match the dimension of the stored embeddings."""

    def __init__(self, got: int, expected: int) -> None:
        super().__init__(
            "vector_dimension_mismatch",
            f"Query vector has {got} values; the stored embeddings have {expected}",
            got=got,
            expected=expected,
        )


@dataclass(frozen=True)
class RetrievalFilters:
    """Metadata filters. Backends apply them BEFORE ranking (F-RET-09), so counts are not reduced.

    `metadata` is JSONB containment against the chunk metadata; `date_after` / `date_before` are
    ISO-8601 strings compared against the chunk's `metadata.date`, else `metadata.created_at`,
    else its creation time; `file_type` is the owning document's file type.
    """

    document_ids: tuple[uuid.UUID, ...] | None = None
    file_type: str | None = None
    metadata: dict[str, Any] | None = None
    date_after: str | None = None
    date_before: str | None = None
    min_chunk_size: int | None = None

    @property
    def is_empty(self) -> bool:
        return (
            not self.document_ids
            and self.file_type is None
            and not self.metadata
            and self.date_after is None
            and self.date_before is None
            and self.min_chunk_size is None
        )


@dataclass(frozen=True)
class RetrievedChunk:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    text: str
    start_char: int
    end_char: int
    metadata: dict[str, Any]
    score: float
    scores: dict[str, float] = field(default_factory=dict)
    rank: int = 0
    stage: str = ""
    # The stored vector, only when a backend was asked `with_vectors=True` (MMR). Strategies strip
    # it from what they return.
    vector: tuple[float, ...] | None = field(default=None, repr=False, compare=False)

    def with_(self, **changes: Any) -> RetrievedChunk:
        return replace(self, **changes)


@dataclass(frozen=True)
class RetrievalRequest:
    query: str
    query_vector: Sequence[float] | None = None
    top_k: int = DEFAULT_TOP_K
    fetch_k: int = DEFAULT_FETCH_K
    alpha: float = DEFAULT_ALPHA
    mmr_lambda: float = DEFAULT_MMR_LAMBDA
    filters: RetrievalFilters | None = None
    parent_size: int = DEFAULT_PARENT_SIZE

    def __post_init__(self) -> None:
        if not 1 <= self.top_k <= MAX_TOP_K:
            raise RetrievalError("invalid_top_k", f"top_k must be 1-{MAX_TOP_K}", top_k=self.top_k)
        if not 1 <= self.fetch_k <= MAX_FETCH_K:
            raise RetrievalError(
                "invalid_fetch_k", f"fetch_k must be 1-{MAX_FETCH_K}", fetch_k=self.fetch_k
            )
        if not 0.0 <= self.alpha <= 1.0:
            raise RetrievalError("invalid_alpha", "alpha must be between 0 and 1")
        if not 0.0 <= self.mmr_lambda <= 1.0:
            raise RetrievalError("invalid_mmr_lambda", "mmr_lambda must be between 0 and 1")
        if self.parent_size < 1:
            raise RetrievalError("invalid_parent_size", "parent_size must be positive")

    @property
    def has_vector(self) -> bool:
        return self.query_vector is not None and len(self.query_vector) > 0


@dataclass(frozen=True)
class RetrievalResult:
    """What a strategy returns. A degraded path is never silent: `status` says so and `notes`
    explain (for example a hybrid query without an embedding runs the keyword leg only)."""

    chunks: list[RetrievedChunk]
    strategy: str
    status: Literal["ok", "degraded"] = "ok"
    notes: tuple[str, ...] = ()
    legs: tuple[str, ...] = ()


class SearchBackend(Protocol):
    """The four operations every strategy is written against. All of them are scoped to one
    project (and one embedding model for the vector leg); filters apply before ranking."""

    async def vector_search(
        self,
        vector: Sequence[float],
        k: int,
        filters: RetrievalFilters | None = None,
        *,
        with_vectors: bool = False,
    ) -> list[RetrievedChunk]:
        """Top `k` by cosine similarity (`score`, higher is better). Chunks without a vector for
        the model are excluded. A zero-norm query returns []."""
        ...

    async def keyword_search(
        self, query: str, k: int, filters: RetrievalFilters | None = None
    ) -> list[RetrievedChunk]:
        """Top `k` by full-text rank (`score`, higher is better). A query with no searchable
        terms returns [] (never an error)."""
        ...

    async def get_chunks(self, ids: Sequence[uuid.UUID]) -> list[RetrievedChunk]:
        """The chunks of this project with these ids, in the order requested (unknown ids dropped).
        `score` is 0."""
        ...

    async def neighbors(self, chunk_id: uuid.UUID, before: int, after: int) -> list[RetrievedChunk]:
        """Up to `before` previous and `after` next chunks of the same document, by chunk index,
        excluding the chunk itself, in document order. `score` is 0."""
        ...


def is_zero_vector(vector: Sequence[float]) -> bool:
    return all(v == 0.0 for v in vector)


def check_finite(vector: Sequence[float]) -> None:
    if not all(math.isfinite(v) for v in vector):
        raise RetrievalError("invalid_query_vector", "Query vector values must be finite numbers")
