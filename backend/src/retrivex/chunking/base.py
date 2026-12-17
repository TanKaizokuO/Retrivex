"""Chunk data model, configuration and errors shared by every strategy.

The invariant every strategy keeps: ``chunk.text == source[chunk.start_char:chunk.end_char]``.
Sizes and overlaps are in characters (decision D7).
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

DEFAULT_CHUNK_SIZE = 512
DEFAULT_OVERLAP = 50
MIN_CHUNK_SIZE = 32
MAX_CHUNK_SIZE = 8192
DEFAULT_METHOD = "recursive"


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


class ChunkConfig(BaseModel):
    """Common chunking parameters (spec F-CHK-01), validated once for every caller."""

    model_config = ConfigDict(extra="forbid")

    method: str = DEFAULT_METHOD
    chunk_size: int = Field(default=DEFAULT_CHUNK_SIZE, ge=MIN_CHUNK_SIZE, le=MAX_CHUNK_SIZE)
    overlap: int = Field(default=DEFAULT_OVERLAP, ge=0)
    min_chunk_size: int = Field(default=100, ge=10)
    threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    threshold_percentile: int = Field(default=90, ge=0, le=100)
    window_size: int = Field(default=1, ge=0, le=1000)

    @model_validator(mode="after")
    def _overlap_below_size(self) -> Self:
        if self.overlap >= self.chunk_size:
            raise ValueError("overlap must be smaller than chunk_size")
        return self


@dataclass(slots=True)
class ChunkingContext:
    """Optional collaborators for strategies that need an embedder or an LLM (P08+)."""

    embedder: Any | None = None
    llm: Any | None = None
    title: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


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
