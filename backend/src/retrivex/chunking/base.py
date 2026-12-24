"""Chunk data model, configuration and errors shared by every strategy.

The invariant every strategy keeps: ``chunk.text == source[chunk.start_char:chunk.end_char]``.
Sizes and overlaps are in characters (decision D7).
"""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

DEFAULT_CHUNK_SIZE = 512
DEFAULT_OVERLAP = 50
MIN_CHUNK_SIZE = 32
MAX_CHUNK_SIZE = 8192
DEFAULT_METHOD = "recursive"
DEFAULT_WINDOW = 3  # sentences per window of sentence_window


class ChunkingError(Exception):
    """Base class for chunking errors that map to an HTTP 400."""


class UnknownChunkingMethod(ChunkingError):
    """The requested method name is not in the registry."""

    def __init__(self, method: str) -> None:
        super().__init__(f"Unknown chunking method: {method}")
        self.method = method


class ChunkingMethodUnavailable(ChunkingError):
    """A known method that has no implementation, or lacks a required dependency."""

    def __init__(self, method: str, reason: str) -> None:
        super().__init__(f"Chunking method '{method}' is unavailable: {reason}")
        self.method = method
        self.reason = reason


@dataclass(frozen=True, slots=True)
class Chunk:
    """A slice of the source text with its exact character span."""

    text: str
    start_char: int
    end_char: int
    index: int
    metadata: dict[str, Any] = field(default_factory=dict)


def check_overlap(chunk_size: int, overlap: int) -> None:
    """The overlap rule, shared with the cost estimator. Raises ``ValueError``."""
    if overlap > chunk_size // 2:
        raise ValueError(
            f"overlap ({overlap}) must be at most half of chunk_size ({chunk_size}): "
            f"{chunk_size // 2} or less"
        )


class ChunkConfig(BaseModel):
    """Common chunking parameters (spec F-CHK-01), validated once for every caller."""

    model_config = ConfigDict(extra="forbid")

    method: str = DEFAULT_METHOD
    chunk_size: int = Field(default=DEFAULT_CHUNK_SIZE, ge=MIN_CHUNK_SIZE, le=MAX_CHUNK_SIZE)
    overlap: int = Field(default=DEFAULT_OVERLAP, ge=0)
    min_chunk_size: int = Field(default=100, ge=10)
    threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    threshold_percentile: int = Field(default=90, ge=0, le=100)
    # Sentences per window. 0 means the method default (sentence_window 3, semantic 1).
    window_size: int = Field(default=0, ge=0, le=1000)
    # sentence_window only: sentences shared by consecutive windows (at most half the window).
    window_overlap: int = Field(default=0, ge=0, le=1000)
    # contextual only: the strategy whose chunks receive a context preamble.
    base_method: str = DEFAULT_METHOD

    @model_validator(mode="after")
    def _overlap_at_most_half(self) -> Self:
        # An overlap close to the size advances a few characters per chunk, so the output is many
        # times the input. At most half keeps it within a small multiple.
        check_overlap(self.chunk_size, self.overlap)
        method = self.base_method if self.method == "contextual" else self.method
        window = self.window_size or DEFAULT_WINDOW
        if method == "sentence_window" and self.window_overlap > window // 2:
            raise ValueError(
                f"window_overlap ({self.window_overlap}) must be at most half of the window "
                f"({window} sentences): {window // 2} or less"
            )
        return self


EmbedFn = Callable[[Sequence[str]], list[list[float]]]
"""Synchronous batch embedder. Async providers are bridged in `chunking.bridges`."""

DEFAULT_CONTEXT_MAX_DOC_CHARS = 24000


@dataclass(frozen=True, slots=True)
class ContextRequest:
    """What a contextual-chunk call gets: the (possibly truncated) document and one chunk."""

    document: str  # the document, truncated to `max_doc_chars` around the chunk
    chunk: str
    title: str
    section: str  # heading path joined with " > " ("" when the document has no headings)
    lead: str  # first sentence of the chunk's section (deterministic hint)
    doc_truncated: bool = False


@dataclass(frozen=True, slots=True)
class ContextOutcome:
    """A generated context and what it cost. `provider` is the LLM provider that wrote it."""

    text: str
    provider: str
    model: str
    cost_usd: float | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0


ContextCacheKey = tuple[str, int, int, str, str, str, str]
"""(document sha, chunk start, chunk end, model, title, section, lead)."""

ContextFn = Callable[[ContextRequest], ContextOutcome]
"""Synchronous per-chunk context writer; may raise `ProviderError` (reported per chunk)."""


@dataclass(slots=True)
class ChunkingContext:
    """Collaborators for strategies that need an embedder or an LLM.

    ``embedder`` (semantic) and ``llm`` (contextual) are synchronous callables so the registry
    signature stays uniform; chunking runs in a worker thread and `chunking.bridges` adapts the
    async providers. Without an embedder, semantic uses the offline hash embedder and labels it in
    the chunk metadata; without ``llm``, contextual uses the deterministic context.
    """

    embedder: EmbedFn | None = None
    embedder_name: str | None = None
    llm: ContextFn | None = None
    llm_model: str | None = None  # part of the contextual cache key
    title: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)  # document metadata (headings, ...)
    max_doc_chars: int = DEFAULT_CONTEXT_MAX_DOC_CHARS
    doc_sha: str | None = None  # contextual cache key part; computed from the text when unset
    cache: dict[ContextCacheKey, ContextOutcome] = field(default_factory=dict)
    stats: dict[str, Any] = field(default_factory=dict)  # filled by the strategies
    check_cancel: Callable[[], None] | None = None  # raises when the surrounding job is cancelled


def build_chunks(
    source: str,
    spans: Iterable[tuple[int, int]],
    metadata: Iterable[dict[str, Any]] | None = None,
) -> list[Chunk]:
    """Turn (start, end) spans into indexed chunks, dropping empty or whitespace-only ones."""
    metas = iter(metadata) if metadata is not None else None
    out: list[Chunk] = []
    for start, end in spans:
        meta = next(metas) if metas is not None else {}
        if start < 0 or end > len(source) or start >= end:
            continue
        text = source[start:end]
        if not text.strip():
            continue
        out.append(Chunk(text=text, start_char=start, end_char=end, index=len(out), metadata=meta))
    return out
