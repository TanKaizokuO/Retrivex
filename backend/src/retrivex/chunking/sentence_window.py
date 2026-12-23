"""Sentence-window chunking (F-CHK-09).

Windows of ``window_size`` consecutive sentences (default 3; 0 means the default) that advance by
``window_size - window_overlap`` sentences. ``window_overlap`` counts sentences and is at most half
of the window (it is separate from the character ``overlap`` of the other strategies, which this
strategy ignores). A "sentence" longer than ``chunk_size`` (logs, CSV, text with no full stops) is
split on lines, then words, and each piece counts as a sentence. Each chunk is the exact source
slice from the first to the last sentence of its window, so about ``window_size * chunk_size`` at
most. Metadata: ``window_sentences`` (sentences in this window), ``first_sentence`` and
``last_sentence`` (0-based indexes).
"""

from retrivex.chunking.base import (
    DEFAULT_WINDOW,
    Chunk,
    ChunkConfig,
    ChunkingContext,
    build_chunks,
)
from retrivex.chunking.recursive import split_region
from retrivex.chunking.text_utils import Span, sentence_spans, trim_span

_LINE_LEVEL = 1  # index of "\n" in recursive.SEPARATORS


def _units(text: str, size: int) -> list[Span]:
    """Sentence spans, none longer than ``size``."""
    out: list[Span] = []
    for start, end in sentence_spans(text):
        if end - start <= size:
            out.append((start, end))
            continue
        for s, e in split_region(text, start, end, size, _LINE_LEVEL):
            trimmed = trim_span(text, s, e)
            if trimmed is not None:
                out.append(trimmed)
    return out


def chunk_sentence_window(
    text: str, config: ChunkConfig, context: ChunkingContext | None = None
) -> list[Chunk]:
    window = config.window_size or DEFAULT_WINDOW
    stride = max(1, window - config.window_overlap)  # ChunkConfig keeps it at half or more
    sentences = _units(text, config.chunk_size)
    n = len(sentences)
    spans: list[tuple[int, int]] = []
    meta: list[dict[str, int]] = []
    first = 0
    while first < n:
        last = min(first + window, n)
        spans.append((sentences[first][0], sentences[last - 1][1]))
        meta.append(
            {"window_sentences": last - first, "first_sentence": first, "last_sentence": last - 1}
        )
        if last >= n:
            break
        first += stride
    return build_chunks(text, spans, meta)
