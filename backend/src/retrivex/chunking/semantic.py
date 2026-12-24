"""Semantic chunking (F-CHK-10): split where adjacent sentence windows stop being similar.

1. Sentences (`sentence_spans`); a sentence longer than ``chunk_size`` is first cut on words, then
   on lines (and only then inside a token), so every unit fits.
2. Units are embedded in batches of 64 through the injected embedder. With none injected the
   offline ``retrivex-hash-384`` embedder is used and named in the metadata (`embedding_model`).
3. The distance at each gap is ``1 - cosine`` between the mean embedding of the ``window_size``
   units before the gap and the ``window_size`` after it (default 1).
4. A gap is a breakpoint when its distance is above the ``threshold_percentile`` (default 90) of all
   gap distances, and the chunk so far is at least ``min_chunk_size`` characters.
5. ``chunk_size`` is a hard maximum: a chunk is closed before it would exceed it (this wins over
   ``min_chunk_size``). Overlap is not used.

Known limit of rule 4, kept on purpose (review A2-5): "above" is strict, so when the percentile
equals the largest distance (several gaps tied at the maximum, which the hash embedder produces for
sentences with no word in common: distance 1.0) no gap is above it and there is no semantic split at
all; only ``chunk_size`` cuts. The semantic-512 cells of the published default sweep were measured
with this rule, and the recommender's rules were fixed on that sweep, so changing it would move the
evidence base. Do not change it without re-measuring and re-deciding those rules.

Metadata: ``sentences``, ``embedding_model``, ``split_distance`` (distance of the gap that opened
the chunk, ``None`` for the first chunk or a size-forced split).
"""

from collections.abc import Sequence
from typing import Any

import numpy as np

from retrivex.chunking.base import Chunk, ChunkConfig, ChunkingContext, EmbedFn, build_chunks
from retrivex.chunking.recursive import LONG_SENTENCE_SEPARATORS, split_region
from retrivex.chunking.text_utils import Span, sentence_spans, trim_span
from retrivex.providers.embeddings.hash import hash_embed

BATCH_SIZE = 64
DEFAULT_EMBEDDER = "retrivex-hash-384"
DEFAULT_DIM = 384


def _hash_embedder(texts: Sequence[str]) -> list[list[float]]:
    return [hash_embed(t, DEFAULT_DIM) for t in texts]


def _units(text: str, size: int) -> list[Span]:
    out: list[Span] = []
    for start, end in sentence_spans(text):
        if end - start <= size:
            out.append((start, end))
            continue
        for s, e in split_region(text, start, end, size, separators=LONG_SENTENCE_SEPARATORS):
            trimmed = trim_span(text, s, e)
            if trimmed is not None:
                out.append(trimmed)
    return out


def _embed(units: list[str], embedder: EmbedFn, context: ChunkingContext | None) -> np.ndarray:
    rows: list[list[float]] = []
    for i in range(0, len(units), BATCH_SIZE):
        if context is not None and context.check_cancel is not None:
            context.check_cancel()
        rows.extend(embedder(units[i : i + BATCH_SIZE]))
    if len(rows) != len(units):
        raise ValueError("the embedder returned a different number of vectors than texts")
    matrix = np.asarray(rows, dtype=np.float64)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.where(norms == 0.0, 1.0, norms)


def gap_distances(vectors: np.ndarray, window: int) -> np.ndarray:
    """Cosine distance across each of the ``n - 1`` gaps between windowed unit means."""
    n = vectors.shape[0]
    cum = np.vstack([np.zeros((1, vectors.shape[1])), np.cumsum(vectors, axis=0)])
    gaps = np.arange(n - 1)
    left_lo = np.maximum(gaps - window + 1, 0)
    right_hi = np.minimum(gaps + 1 + window, n)
    left = (cum[gaps + 1] - cum[left_lo]) / (gaps + 1 - left_lo)[:, None]
    right = (cum[right_hi] - cum[gaps + 1]) / (right_hi - gaps - 1)[:, None]
    denom = np.linalg.norm(left, axis=1) * np.linalg.norm(right, axis=1)
    cosine = np.where(
        denom == 0.0, 0.0, np.einsum("ij,ij->i", left, right) / np.where(denom == 0.0, 1.0, denom)
    )
    return np.asarray(1.0 - np.clip(cosine, -1.0, 1.0))


def chunk_semantic(
    text: str, config: ChunkConfig, context: ChunkingContext | None = None
) -> list[Chunk]:
    size = config.chunk_size
    units = _units(text, size)
    if not units:
        return []
    embedder: EmbedFn = _hash_embedder
    model = DEFAULT_EMBEDDER
    if context is not None and context.embedder is not None:
        embedder, model = context.embedder, context.embedder_name or "custom"

    breakpoints: set[int] = set()  # gap i sits between unit i and unit i + 1
    distances = np.zeros(0)
    if len(units) > 1:
        vectors = _embed([text[s:e] for s, e in units], embedder, context)
        distances = gap_distances(vectors, config.window_size if config.window_size > 0 else 1)
        cutoff = float(np.percentile(distances, config.threshold_percentile))
        breakpoints = {i for i, d in enumerate(distances) if d > cutoff}

    spans: list[Span] = []
    metadata: list[dict[str, Any]] = []
    group_first = 0
    split_distance: float | None = None
    for j in range(1, len(units) + 1):
        if j < len(units):
            group_len = units[j - 1][1] - units[group_first][0]
            forced = units[j][1] - units[group_first][0] > size
            wanted = (j - 1) in breakpoints and group_len >= config.min_chunk_size
            if not (forced or wanted):
                continue
            next_distance = round(float(distances[j - 1]), 4) if wanted else None
        else:
            next_distance = None
        spans.append((units[group_first][0], units[j - 1][1]))
        metadata.append(
            {
                "sentences": j - group_first,
                "embedding_model": model,
                "split_distance": split_distance,
            }
        )
        group_first, split_distance = j, next_distance
    return build_chunks(text, spans, metadata)
