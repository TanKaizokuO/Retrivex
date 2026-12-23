"""Sentence-packing chunker (F-CHK-04)."""

from typing import Any

from retrivex.chunking.base import Chunk, ChunkConfig, ChunkingContext, build_chunks
from retrivex.chunking.recursive import split_region
from retrivex.chunking.text_utils import Span, apply_overlap, sentence_spans, trim_span

# For a sentence longer than the size: words, then lines (a run without spaces, such as a column
# of identifiers, still has them), and only then characters.
_LONG_SENTENCE_SEPARATORS = (" ", "\n", "")


def chunk_sentence(
    text: str, config: ChunkConfig, context: ChunkingContext | None = None
) -> list[Chunk]:
    """Pack whole sentences up to the size; a longer sentence is split on words, then lines.

    Chunks are exact source slices (original newlines kept). Overlap is carried backwards from the
    previous chunk and snapped to a word boundary.
    """
    size, overlap = config.chunk_size, config.overlap
    limit = max(1, size - overlap)
    bases: list[Span] = []
    counts: list[int] = []
    group: list[Span] = []

    def flush() -> None:
        if group:
            bases.append((group[0][0], group[-1][1]))
            counts.append(len(group))
            group.clear()

    for start, end in sentence_spans(text):
        if end - start > limit:
            flush()
            for s, e in split_region(text, start, end, limit, separators=_LONG_SENTENCE_SEPARATORS):
                trimmed = trim_span(text, s, e)
                if trimmed is not None:
                    bases.append(trimmed)
                    counts.append(1)
            continue
        if group and end - group[0][0] > limit:
            flush()
        group.append((start, end))
    flush()

    spans = apply_overlap(text, bases, overlap)
    metadata: list[dict[str, Any]] = [{"sentences": c} for c in counts]
    return build_chunks(text, spans, metadata)
