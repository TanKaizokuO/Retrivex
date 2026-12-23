"""Fixed-size character windows (F-CHK-03)."""

from retrivex.chunking.base import Chunk, ChunkConfig, ChunkingContext, build_chunks


def chunk_fixed(
    text: str, config: ChunkConfig, context: ChunkingContext | None = None
) -> list[Chunk]:
    """Windows of ``chunk_size`` characters advancing by ``chunk_size - overlap`` (always >= 1).

    ``ChunkConfig`` guarantees ``overlap <= chunk_size // 2``; the step is still clamped so a
    hand-built config can never stall.
    """
    n = len(text)
    size = config.chunk_size
    step = max(1, size - config.overlap)
    spans: list[tuple[int, int]] = []
    start = 0
    while start < n:
        end = min(start + size, n)
        spans.append((start, end))
        if end >= n:
            break
        start += step
    return build_chunks(text, spans)
