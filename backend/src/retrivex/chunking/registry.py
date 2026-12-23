"""The one chunking registry: a single name set for every caller (decision D8, PQ-07).

Names: fixed, sentence, paragraph, recursive, heading_based, code_aware, sentence_window,
semantic, contextual. ``agentic`` is dropped. Strategies added in later phases call
``register_chunker`` (or fill in their entry here) and the invariant suite picks them up.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace

from retrivex.chunking.base import (
    Chunk,
    ChunkConfig,
    ChunkingContext,
    ChunkingMethodUnavailable,
    UnknownChunkingMethod,
)
from retrivex.chunking.code_aware import chunk_code_aware
from retrivex.chunking.contextual import chunk_contextual
from retrivex.chunking.fixed import chunk_fixed
from retrivex.chunking.heading_based import chunk_heading_based
from retrivex.chunking.paragraph import chunk_paragraph
from retrivex.chunking.recursive import chunk_recursive
from retrivex.chunking.semantic import chunk_semantic
from retrivex.chunking.sentence import chunk_sentence
from retrivex.chunking.sentence_window import chunk_sentence_window

Chunker = Callable[[str, ChunkConfig, ChunkingContext | None], list[Chunk]]


@dataclass(frozen=True, slots=True)
class ChunkerSpec:
    """Registry entry: the implementation (None until its phase lands) plus catalogue metadata."""

    name: str
    description: str
    params: tuple[str, ...]
    size_controlled: bool = False
    needs_embedder: bool = False
    needs_llm: bool = False
    fn: Chunker | None = None

    @property
    def implemented(self) -> bool:
        return self.fn is not None


_SPECS: dict[str, ChunkerSpec] = {
    spec.name: spec
    for spec in (
        ChunkerSpec(
            "fixed",
            "Fixed windows of chunk_size characters.",
            ("chunk_size", "overlap"),
            size_controlled=True,
            fn=chunk_fixed,
        ),
        ChunkerSpec(
            "sentence",
            "Whole sentences packed to the size.",
            ("chunk_size", "overlap"),
            size_controlled=True,
            fn=chunk_sentence,
        ),
        ChunkerSpec(
            "paragraph",
            "Blank-line separated paragraphs packed to the size.",
            ("chunk_size", "overlap"),
            size_controlled=True,
            fn=chunk_paragraph,
        ),
        ChunkerSpec(
            "recursive",
            "Splits on paragraphs, lines, sentences, words, then characters.",
            ("chunk_size", "overlap"),
            size_controlled=True,
            fn=chunk_recursive,
        ),
        ChunkerSpec(
            "heading_based",
            "One chunk per heading section; long sections are sub-split.",
            ("chunk_size", "overlap"),
            size_controlled=True,
            fn=chunk_heading_based,
        ),
        ChunkerSpec(
            "code_aware",
            "Keeps fenced code and top-level definitions together; prose by paragraph.",
            ("chunk_size", "overlap"),
            size_controlled=True,
            fn=chunk_code_aware,
        ),
        ChunkerSpec(
            "sentence_window",
            "Windows of consecutive sentences that advance by window minus overlap.",
            ("window_size", "window_overlap", "chunk_size"),
            fn=chunk_sentence_window,
        ),
        ChunkerSpec(
            "semantic",
            "Splits where embedding similarity between sentence windows drops.",
            ("threshold_percentile", "min_chunk_size", "window_size", "chunk_size"),
            size_controlled=True,
            needs_embedder=True,
            fn=chunk_semantic,
        ),
        ChunkerSpec(
            "contextual",
            "A base strategy plus a per-chunk context for embedding.",
            ("base_method", "chunk_size", "overlap"),
            size_controlled=True,
            needs_llm=True,
            fn=chunk_contextual,
        ),
    )
}


def method_names() -> list[str]:
    """Every registered name, implemented or not (the one name set)."""
    return list(_SPECS)


def implemented_methods() -> list[str]:
    """Names that currently have an implementation (the invariant suite runs over these)."""
    return [name for name, spec in _SPECS.items() if spec.implemented]


def list_specs() -> list[ChunkerSpec]:
    return list(_SPECS.values())


def get_spec(method: str) -> ChunkerSpec:
    try:
        return _SPECS[method]
    except KeyError:
        raise UnknownChunkingMethod(method) from None


def register_chunker(
    name: str,
    fn: Chunker,
    *,
    size_controlled: bool | None = None,
    needs_embedder: bool | None = None,
    needs_llm: bool | None = None,
) -> None:
    """Attach an implementation to a registered name, optionally overriding its metadata."""
    spec = get_spec(name)
    updates: dict[str, object] = {"fn": fn}
    if size_controlled is not None:
        updates["size_controlled"] = size_controlled
    if needs_embedder is not None:
        updates["needs_embedder"] = needs_embedder
    if needs_llm is not None:
        updates["needs_llm"] = needs_llm
    _SPECS[name] = replace(spec, **updates)  # type: ignore[arg-type]


def chunk_text(
    text: str, config: ChunkConfig, context: ChunkingContext | None = None
) -> list[Chunk]:
    """Dispatch ``config.method``; empty or whitespace-only input yields no chunks."""
    spec = get_spec(config.method)
    if spec.fn is None:
        raise ChunkingMethodUnavailable(spec.name, "not implemented yet")
    if not text.strip():
        return []
    return spec.fn(text, config, context)
