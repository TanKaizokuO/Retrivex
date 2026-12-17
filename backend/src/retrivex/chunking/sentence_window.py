"""Sentence-window chunking (F-CHK-09).

Windows of ``window_size`` consecutive sentences (default 3; 0 means the default) that advance by
``window_size - window_overlap`` sentences. ``window_overlap`` counts sentences and must be smaller
than the window (it is separate from the character ``overlap`` of the other strategies, which this
strategy ignores). Each chunk is the exact source slice from the first to the last sentence of its
window. Metadata: ``window_sentences`` (sentences in this window), ``first_sentence`` and
``last_sentence`` (0-based indexes).
"""

from retrivex.chunking.base import Chunk, ChunkConfig, ChunkingContext, ChunkingError, build_chunks
from retrivex.chunking.text_utils import sentence_spans

DEFAULT_WINDOW = 3


def resolve_window(config: ChunkConfig) -> tuple[int, int]:
    """(window, overlap) in sentences, validated."""
    window = config.window_size if config.window_size > 0 else DEFAULT_WINDOW
    if config.window_overlap >= window:
        raise ChunkingError(
            f"window_overlap ({config.window_overlap}) must be smaller than the window ({window})"
        )
    return window, config.window_overlap


def chunk_sentence_window(
    text: str, config: ChunkConfig, context: ChunkingContext | None = None
) -> list[Chunk]:
    window, overlap = resolve_window(config)
    stride = window - overlap
    sentences = sentence_spans(text)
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
