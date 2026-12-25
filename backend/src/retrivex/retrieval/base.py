"""Shared retrieval types: the chunk record, the request, filters and the `SearchBackend` protocol.

Pure logic: no FastAPI and no database imports. Two backends implement `SearchBackend`: Postgres
(`pg_backend`, the product) and in-memory (`memory_backend`, benchmark and exported app).

Score contract: `RetrievedChunk.score` is the strategy's final score; `scores` keeps the raw and
normalised legs (`vector`, `keyword`, `vector_norm`, `keyword_norm`, `mmr`). `rank` is 1-based.
"""

from __future__ import annotations

import math
import re
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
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
FUSION_POOL = 40  # floor of `candidate_pool`
DEFAULT_WINDOW = 3  # sentences on each side of the best sentence (F-RET-06)
MAX_WINDOW = 10
DEFAULT_VARIANTS = 3  # queries including the original (F-QRY-05)
MAX_VARIANTS = 5


def candidate_pool(top_k: int, fetch_k: int) -> int:
    """How many candidates each leg of semantic, keyword, hybrid and metadata-filter search
    fetches: `max(FUSION_POOL, fetch_k, 2 * top_k)`.

    The hybrid score is a min-max over this pool, so the pool must not depend on how many results
    the caller wants: up to `top_k` 20 (at the default `fetch_k`) every caller scores alike and a
    shorter ranking is the start of a longer one. 40 is also pgvector's default `hnsw.ef_search`.
    """
    return max(FUSION_POOL, fetch_k, 2 * top_k)


# Turns texts into vectors (the query's embedding model). Raise `EmbedFailure` when it cannot.
EmbedFn = Callable[[Sequence[str]], Awaitable[list[list[float]]]]

AugmentationKind = Literal["multi_query", "hyde", "expansion"]


class EmbedFailure(Exception):
    """An embedding call failed. Strategies catch it, say so in `notes` and degrade."""


@dataclass(frozen=True)
class AugmentationResult:
    """Outcome of one query augmentation. A failure is never hidden: `status="failed"` says so,
    `error` says why, and `queries` is then just the original query (never the prompt text).

    `queries` are the texts to retrieve with: the original plus variants (multi_query), the
    hypothetical answer (hyde) or the expanded query (expansion). `source` is `fake` for the
    offline model, else `llm`.
    """

    kind: AugmentationKind
    status: Literal["ok", "failed"]
    queries: tuple[str, ...]
    error: str | None = None
    source: Literal["llm", "fake"] = "llm"
    provider: str | None = None
    model: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float | None = 0.0
    cached: bool = False
    latency_ms: float = 0.0
    calls: int = 0  # LLM calls made (0 for a cache hit or when none was needed)
    metadata: dict[str, Any] = field(default_factory=dict)


class QueryAugmenter(Protocol):
    """Writes the augmented queries for one request (`retrieval.augment.Augmenter`)."""

    async def generate(
        self, kind: AugmentationKind, query: str, variants: int = DEFAULT_VARIANTS
    ) -> AugmentationResult: ...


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


_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?")
DAY_LENGTH = len("2026-01-01")


def date_bound(value: str) -> str:
    """`value`, an ISO date or date-time, as the text stored dates are compared with: a day as it
    is, a date-time in UTC as `YYYY-MM-DDTHH:MM:SSZ` (one without a zone is UTC). `ValueError`
    for anything else."""
    if not _ISO_DATE.fullmatch(value):
        raise ValueError("must be an ISO date (2026-01-31) or date-time (2026-01-31T09:00:00Z)")
    parsed = datetime.fromisoformat(value)  # rejects a month 13 and the like
    if len(value) == DAY_LENGTH:
        return value
    if parsed.tzinfo is not None:
        try:
            parsed = parsed.astimezone(UTC)
        except OverflowError:
            raise ValueError("must be between the years 1 and 9999 in UTC") from None
    return parsed.replace(tzinfo=None).isoformat(timespec="seconds") + "Z"


@dataclass(frozen=True)
class RetrievalFilters:
    """Metadata filters. Backends apply them BEFORE ranking (F-RET-09), so counts are not reduced.

    `metadata` is JSONB containment against the chunk metadata; `date_after` / `date_before` are
    ISO-8601 strings compared against the chunk's `metadata.date`, else `metadata.created_at`,
    else its creation time; `file_type` is the owning document's file type. A bare day as
    `date_before` includes that day.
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
    # What the retriever indexed when that differs from `text` (the context prefix of a
    # contextual chunk). Rerankers score it; answers and displays use `text`.
    index_text: str | None = field(default=None, repr=False, compare=False)
    # (document id, chunk index), set by a backend whose chunk ids are random, to order ties.
    position: tuple[uuid.UUID, int] | None = field(default=None, repr=False, compare=False)

    @property
    def tie_key(self) -> tuple[tuple[uuid.UUID, int] | tuple[()], int]:
        """What orders equal scores: the position when the backend gave one, else the id."""
        return (self.position or (), self.chunk_id.int)

    @property
    def ranking_text(self) -> str:
        """The text to score this chunk by: what the retriever indexed."""
        return self.index_text or self.text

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
    window: int = DEFAULT_WINDOW  # sentence_window: sentences each side of the best one
    variants: int = DEFAULT_VARIANTS  # multi_query: queries including the original
    children: tuple[str, ...] | None = None  # ensemble: child strategies (default semantic+keyword)
    rrf_k: int = RRF_K
    base_method: str = "hybrid"  # multi_query / hyde / query_expansion: the strategy they wrap
    # Services the strategies may need. Without them a strategy degrades (and says so) or, for
    # augmentation, raises `llm_required`.
    embed: EmbedFn | None = field(default=None, compare=False, repr=False)
    augmenter: QueryAugmenter | None = field(default=None, compare=False, repr=False)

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
        if not 0 <= self.window <= MAX_WINDOW:
            raise RetrievalError("invalid_window", f"window must be 0-{MAX_WINDOW}")
        if not 1 <= self.variants <= MAX_VARIANTS:
            raise RetrievalError("invalid_variants", f"variants must be 1-{MAX_VARIANTS}")
        if self.rrf_k < 1:
            raise RetrievalError("invalid_rrf_k", "rrf_k must be positive")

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


def window_index_text(hit: RetrievedChunk, window_text: str) -> str | None:
    """`index_text` for a hit whose text was replaced by a wider or narrower window: the context
    the hit was indexed with, in front of the new text (None when it had none)."""
    if hit.index_text is None or not hit.index_text.endswith(hit.text):
        return None
    return hit.index_text[: len(hit.index_text) - len(hit.text)] + window_text


class SearchBackend(Protocol):
    """The operations every strategy is written against. All of them are scoped to one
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

    async def document_texts(self, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, str]:
        """The extracted text of these documents of the project. Documents whose text is not
        available are left out (callers then work from the chunk text)."""
        ...


def is_zero_vector(vector: Sequence[float]) -> bool:
    return all(v == 0.0 for v in vector)


def check_finite(vector: Sequence[float]) -> None:
    if not all(math.isfinite(v) for v in vector):
        raise RetrievalError("invalid_query_vector", "Query vector values must be finite numbers")
