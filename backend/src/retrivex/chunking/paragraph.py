"""Paragraph-packing chunker (F-CHK-05)."""

from typing import Any

from retrivex.chunking.base import Chunk, ChunkConfig, ChunkingContext, build_chunks
from retrivex.chunking.recursive import chunk_region
from retrivex.chunking.text_utils import Span, paragraph_spans

_LINE_LEVEL = 1  # index of "\n" in recursive.SEPARATORS


def chunk_paragraph(
    text: str, config: ChunkConfig, context: ChunkingContext | None = None
) -> list[Chunk]:
    """Pack consecutive paragraphs (blank-line separated) while the slice fits ``chunk_size``.

    No overlap between packed chunks. A paragraph longer than ``chunk_size`` is split with the
    recursive chunker (which applies the configured overlap inside that paragraph only).
    """
    size = config.chunk_size
    spans: list[Span] = []
    metadata: list[dict[str, Any]] = []
    group: list[Span] = []

    def flush() -> None:
        if group:
            spans.append((group[0][0], group[-1][1]))
            metadata.append({"paragraphs": len(group)})
            group.clear()

    for start, end in paragraph_spans(text):
        if end - start > size:
            flush()
            for s, e in chunk_region(text, start, end, size, config.overlap, _LINE_LEVEL):
                spans.append((s, e))
                metadata.append({"paragraphs": 1, "split": True})
            continue
        if group and end - group[0][0] > size:
            flush()
        group.append((start, end))
    flush()
    return build_chunks(text, spans, metadata)
