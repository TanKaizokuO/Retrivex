"""Heading-based chunking (F-CHK-07): one chunk per heading section.

A section is the heading line plus the text up to the next heading. Sections longer than
``chunk_size`` are sub-split with the recursive chunker. Metadata: ``heading`` (title or None),
``level`` (0 before the first heading), ``heading_path`` (list of titles, outermost first).
"""

from typing import Any

from retrivex.chunking.base import Chunk, ChunkConfig, ChunkingContext, build_chunks
from retrivex.chunking.headings import find_headings, heading_paths, section_spans
from retrivex.chunking.recursive import chunk_region
from retrivex.chunking.text_utils import Span, trim_span


def chunk_heading_based(
    text: str, config: ChunkConfig, context: ChunkingContext | None = None
) -> list[Chunk]:
    metadata_in = context.metadata if context is not None else {}
    headings = find_headings(text, metadata_in.get("headings"), metadata_in.get("file_type"))
    paths = heading_paths(headings)
    spans: list[Span] = []
    metadata: list[dict[str, Any]] = []
    for (lo, hi), idx in section_spans(text, headings):
        heading = headings[idx] if idx >= 0 else None
        base: dict[str, Any] = {
            "heading": heading.title if heading else None,
            "level": heading.level if heading else 0,
            "heading_path": list(paths[idx]) if idx >= 0 else [],
        }
        trimmed = trim_span(text, lo, hi)
        if trimmed is None:
            continue
        if trimmed[1] - trimmed[0] <= config.chunk_size:
            spans.append(trimmed)
            metadata.append(base)
            continue
        parts = chunk_region(text, lo, hi, config.chunk_size, config.overlap)
        for part_no, part in enumerate(parts, start=1):
            spans.append(part)
            metadata.append({**base, "section_part": part_no, "section_parts": len(parts)})
    return build_chunks(text, spans, metadata)
