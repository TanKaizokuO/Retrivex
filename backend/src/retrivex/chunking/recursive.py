"""Recursive splitting on a separator ladder with exact offsets (F-CHK-06)."""

import re

from retrivex.chunking.base import Chunk, ChunkConfig, ChunkingContext, build_chunks
from retrivex.chunking.text_utils import Span, apply_overlap, trim_span

SEPARATORS: tuple[str, ...] = ("\n\n", "\n", ". ", " ", "")
# For one sentence longer than the size: words, then lines (a run without spaces, such as a column
# of identifiers, still has them), and only then characters.
LONG_SENTENCE_SEPARATORS: tuple[str, ...] = (" ", "\n", "")
# The first level is a blank line with either line ending; the text itself is never normalised.
_BLANK_LINE = re.compile(r"\n\r?\n")


def _separator_end(text: str, sep: str, pos: int, hi: int) -> int:
    """The offset just past the next separator in ``text[pos:hi]``, or ``hi`` when there is none."""
    if sep == "\n\n":
        m = _BLANK_LINE.search(text, pos, hi)
        return hi if m is None else m.end()
    found = text.find(sep, pos, hi)
    return hi if found < 0 else found + len(sep)


def split_region(
    text: str,
    lo: int,
    hi: int,
    limit: int,
    level: int = 0,
    separators: tuple[str, ...] = SEPARATORS,
) -> list[Span]:
    """Split ``text[lo:hi]`` into ascending, non-overlapping spans of at most ``limit`` chars.

    Pieces keep their trailing separator and are packed greedily; a piece that is still too long is
    split with the next separator. Positions are searched on the source, so offsets are exact. The
    result covers every character of the region.
    """
    if hi - lo <= limit:
        return [(lo, hi)]
    sep = separators[level]
    if sep == "":
        return [(s, min(s + limit, hi)) for s in range(lo, hi, limit)]

    out: list[Span] = []
    group_start = lo
    group_end = lo
    pos = lo
    while pos < hi:
        piece_end = _separator_end(text, sep, pos, hi)
        if piece_end - pos > limit:
            if group_end > group_start:
                out.append((group_start, group_end))
            out.extend(split_region(text, pos, piece_end, limit, level + 1, separators))
            group_start = group_end = piece_end
        elif piece_end - group_start > limit:
            if group_end > group_start:
                out.append((group_start, group_end))
            group_start, group_end = pos, piece_end
        else:
            if group_end == group_start:
                group_start = pos
            group_end = piece_end
        pos = piece_end
    if group_end > group_start:
        out.append((group_start, group_end))
    return out


def chunk_region(
    text: str, lo: int, hi: int, size: int, overlap: int, level: int = 0
) -> list[Span]:
    """Recursive chunk spans for ``text[lo:hi]`` with overlap at every join, each <= ``size``."""
    limit = max(1, size - overlap)
    bases: list[Span] = []
    for start, end in split_region(text, lo, hi, limit, level):
        trimmed = trim_span(text, start, end)
        if trimmed is not None:
            bases.append(trimmed)
    return apply_overlap(text, bases, overlap)


def chunk_recursive(
    text: str, config: ChunkConfig, context: ChunkingContext | None = None
) -> list[Chunk]:
    spans = chunk_region(text, 0, len(text), config.chunk_size, config.overlap)
    return build_chunks(text, spans)
