"""Sentence-window retrieval (F-RET-06): a retriever, distinct from the sentence-window chunker.

1. Vector-search the chunks for the query (`2 * top_k`, same filters).
2. Split each hit's text into sentences (the shared splitter; abbreviations and decimals do not
   split) and embed all the sentences of all hits in ONE request.
3. The best sentence of a hit is the one most cosine-similar to the query; the hit's `score` is that
   similarity (the chunk's own score is kept in `scores["chunk"]`).
4. The returned text is the best sentence plus `window` sentences on each side. The window is cut
   from the document's extracted text, so it can reach past the chunk's edges; when the document
   text is not available it is cut from the chunk text alone (`metadata.window_source`).

An embedding failure is never fatal and never silent (spec bug fix): the hits come back with their
own text and score, `status="degraded"` and a note. Hits whose windows overlap in one document are
merged into the better-scored one.
"""

from __future__ import annotations

import bisect
import logging
import uuid

import numpy as np

from retrivex.chunking.text_utils import sentence_spans
from retrivex.retrieval.base import (
    EmbedFailure,
    RetrievalRequest,
    RetrievalResult,
    RetrievedChunk,
    SearchBackend,
    window_index_text,
)
from retrivex.retrieval.strategies import NO_VECTOR_NOTE, ZERO_VECTOR_NOTE, _rank

logger = logging.getLogger(__name__)

MAX_SENTENCES_PER_CHUNK = 40
NO_EMBED_NOTE = "no embedding service: hits keep their own text and score"
EMBED_FAILED_NOTE = "sentence embedding failed: hits keep their own text and score"


def _unit(vectors: list[list[float]]) -> np.ndarray:
    matrix = np.asarray(vectors, dtype=np.float64)
    norms = np.linalg.norm(matrix, axis=1)
    return np.divide(matrix, norms[:, None], out=np.zeros_like(matrix), where=norms[:, None] > 0)


def _chunk_sentences(hit: RetrievedChunk) -> list[tuple[int, int]]:
    spans = sentence_spans(hit.text)[:MAX_SENTENCES_PER_CHUNK]
    return spans or [(0, len(hit.text))]


def _window_from_document(
    hit: RetrievedChunk,
    sentence: tuple[int, int],
    document: str,
    doc_spans: list[tuple[int, int]],
    window: int,
) -> tuple[str, int, int, int, int] | None:
    """(text, start, end, sentence_index, sentences_in_window) cut from the document, or None
    when the chunk text is not an exact slice of it."""
    if len(hit.text) != hit.end_char - hit.start_char or not doc_spans:
        return None
    absolute = hit.start_char + sentence[0]
    if document[absolute : hit.start_char + sentence[1]] != hit.text[sentence[0] : sentence[1]]:
        return None
    index = max(bisect.bisect_right([s for s, _ in doc_spans], absolute) - 1, 0)
    first, last = max(index - window, 0), min(index + window, len(doc_spans) - 1)
    start, end = doc_spans[first][0], doc_spans[last][1]
    return document[start:end], start, end, index, last - first + 1


def _window_from_chunk(
    hit: RetrievedChunk, spans: list[tuple[int, int]], best: int, window: int
) -> tuple[str, int, int, int, int]:
    first, last = max(best - window, 0), min(best + window, len(spans) - 1)
    lo, hi = spans[first][0], spans[last][1]
    exact = len(hit.text) == hit.end_char - hit.start_char
    start = hit.start_char + lo if exact else hit.start_char
    end = hit.start_char + hi if exact else hit.end_char
    return hit.text[lo:hi], start, end, best, last - first + 1


def document_windows(document: str, window: int) -> list[tuple[int, int]]:
    """The character range of every window `sentence_window` can cut from `document`."""
    spans = sentence_spans(document)
    last = len(spans) - 1
    return [
        (spans[max(i - window, 0)][0], spans[min(i + window, last)][1]) for i in range(len(spans))
    ]


async def sentence_window(backend: SearchBackend, request: RetrievalRequest) -> RetrievalResult:
    if not request.has_vector:
        return RetrievalResult([], "sentence_window", "degraded", (NO_VECTOR_NOTE,))
    assert request.query_vector is not None
    query_vector = request.query_vector
    if all(v == 0.0 for v in query_vector):
        return RetrievalResult([], "sentence_window", "degraded", (ZERO_VECTOR_NOTE,))
    hits = await backend.vector_search(query_vector, 2 * request.top_k, request.filters)
    if not hits:
        return RetrievalResult([], "sentence_window", "ok", (), ("vector",))

    def fallback(note: str) -> RetrievalResult:
        kept = [h.with_(scores={**h.scores, "chunk": h.score}) for h in hits[: request.top_k]]
        return RetrievalResult(
            _rank(kept, "sentence_window"), "sentence_window", "degraded", (note,), ("vector",)
        )

    if request.embed is None:
        return fallback(NO_EMBED_NOTE)
    per_hit = [_chunk_sentences(h) for h in hits]
    texts = [h.text[s:e] for h, spans in zip(hits, per_hit, strict=True) for s, e in spans]
    try:
        vectors = await request.embed(texts)
    except EmbedFailure:
        logger.warning("sentence_window embedding failed", extra={"sentences": len(texts)})
        return fallback(EMBED_FAILED_NOTE)
    if len(vectors) != len(texts):
        return fallback(EMBED_FAILED_NOTE)
    unit = _unit(vectors)
    q = np.asarray(query_vector, dtype=np.float64)
    sims = unit @ (q / np.linalg.norm(q))

    documents = await backend.document_texts(sorted({h.document_id for h in hits}, key=str))
    doc_spans: dict[uuid.UUID, list[tuple[int, int]]] = {}
    scored: list[RetrievedChunk] = []
    offset = 0
    for hit, spans in zip(hits, per_hit, strict=True):
        local = sims[offset : offset + len(spans)]
        offset += len(spans)
        best = int(np.argmax(local))  # the first of equal maxima
        score = float(local[best])
        built = None
        document = documents.get(hit.document_id)
        if document is not None:
            if hit.document_id not in doc_spans:
                doc_spans[hit.document_id] = sentence_spans(document)
            built = _window_from_document(
                hit, spans[best], document, doc_spans[hit.document_id], request.window
            )
        source = "document"
        if built is None:
            built, source = _window_from_chunk(hit, spans, best, request.window), "chunk"
        text, start, end, index, count = built
        best_text = hit.text[spans[best][0] : spans[best][1]]
        scored.append(
            hit.with_(
                text=text,
                index_text=window_index_text(hit, text),
                start_char=start,
                end_char=end,
                score=score,
                scores={"sentence": score, "chunk": hit.score},
                metadata={
                    **hit.metadata,
                    "best_sentence": best_text,
                    "sentence_index": index,
                    "window_sentences": count,
                    "window_source": source,
                },
            )
        )
    scored.sort(key=lambda c: (-c.score, c.chunk_id.int))
    kept: list[RetrievedChunk] = []
    for candidate in scored:  # best first: a window overlapping a better one is dropped
        if len(kept) >= request.top_k:
            break
        if any(
            k.document_id == candidate.document_id
            and candidate.start_char < k.end_char
            and k.start_char < candidate.end_char
            for k in kept
        ):
            continue
        kept.append(candidate)
    return RetrievalResult(_rank(kept, "sentence_window"), "sentence_window", "ok", (), ("vector",))
