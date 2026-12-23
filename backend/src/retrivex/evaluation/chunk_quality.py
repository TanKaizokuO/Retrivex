"""Chunk quality (F-EVL-08): boundary, size and optional semantic coherence per chunk.

Boundary and size are pure heuristics. Coherence is the mean pairwise cosine similarity of the
chunk's sentence embeddings (all sentences of all chunks go to the embedder in one request). It
is quadratic in the sentence count, so a chunk with more than `MAX_SENTENCES` sentences is scored
on its first `MAX_SENTENCES` and says so. Abbreviations ("Dr. Smith") split a sentence wrongly; this
is a known limit of the regex splitter.

Overall = mean of the scores that could be computed; the result lists which ones it used.
"""

import math
import re
from dataclasses import dataclass, field

import numpy as np

from retrivex.errors import AppError, is_spending_limit
from retrivex.evaluation.schemas import MetricResult, errored, ok, skipped
from retrivex.providers.embeddings.base import Embedder

DEFAULT_TARGET_SIZE = 512  # characters (D7); the one default for chunk size
MAX_SENTENCES = 200
ENDING_CHARACTERS = frozenset(".!?\"')]")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def split_sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_RE.split(text) if s.strip()]


def boundary_score(text: str) -> float:
    """1.0, minus 0.5 when the first character is a lowercase letter, minus 0.5 when the last
    character is not one of . ! ? " ' ) ]; floor 0. Empty text scores 0.0."""
    stripped = text.strip()
    if not stripped:
        return 0.0
    score = 1.0
    if stripped[0].islower():
        score -= 0.5
    if stripped[-1] not in ENDING_CHARACTERS:
        score -= 0.5
    return max(0.0, score)


def size_score(length: int, target: int = DEFAULT_TARGET_SIZE) -> float:
    """exp(-((length - target) / target)^2) in characters; an empty chunk scores 0.0."""
    if length <= 0:
        return 0.0
    return math.exp(-(((length - target) / target) ** 2))


def coherence_from_embeddings(vectors: list[list[float]]) -> float:
    """Mean pairwise cosine similarity, clamped to [0, 1]; one vector or fewer gives 1.0."""
    if len(vectors) <= 1:
        return 1.0
    matrix = np.asarray(vectors, dtype=np.float64)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0.0] = 1.0
    unit = matrix / norms
    sims = unit @ unit.T
    upper = sims[np.triu_indices(len(vectors), k=1)]
    return max(0.0, min(1.0, float(upper.mean())))


@dataclass
class ChunkQuality:
    boundary: MetricResult
    size: MetricResult
    coherence: MetricResult
    overall: float | None
    components: list[str] = field(default_factory=list)


def _overall(parts: dict[str, MetricResult]) -> tuple[float | None, list[str]]:
    used = {k: v.value for k, v in parts.items() if v.value is not None}
    if not used:
        return None, []
    return round(sum(used.values()) / len(used), 4), sorted(used)


async def score_chunks(
    texts: list[str],
    targets: list[int],
    embedder: Embedder | None,
) -> list[ChunkQuality]:
    """Quality of each chunk. `embedder=None` skips coherence (reported as skipped)."""
    sentences = [split_sentences(t)[: MAX_SENTENCES + 1] for t in texts]
    coherence: list[MetricResult]
    if embedder is None:
        coherence = [skipped("coherence", "coherence was not requested") for _ in texts]
    else:
        coherence = await _coherence(texts, sentences, embedder)
    out: list[ChunkQuality] = []
    for text, target, coh in zip(texts, targets, coherence, strict=True):
        parts = {
            "boundary": ok("boundary", boundary_score(text), length=len(text)),
            "size": ok("size", size_score(len(text), target), length=len(text), target=target),
            "coherence": coh,
        }
        overall, used = _overall(parts)
        out.append(ChunkQuality(parts["boundary"], parts["size"], coh, overall, used))
    return out


async def _coherence(
    texts: list[str], sentences: list[list[str]], embedder: Embedder
) -> list[MetricResult]:
    cut = [s[:MAX_SENTENCES] for s in sentences]
    flat = [sentence for chunk in cut for sentence in chunk]
    vectors: list[list[float]] = []
    if flat:
        try:
            vectors = await embedder.embed_documents(flat)
        except AppError as exc:
            if is_spending_limit(exc):
                raise
            reason = f"embedding failed: {exc.message}"
            return [
                skipped("coherence", "the chunk is empty")
                if not t.strip()
                else errored("coherence", reason, provider=embedder.provider)
                for t in texts
            ]
    results: list[MetricResult] = []
    offset = 0
    for text, original, kept in zip(texts, sentences, cut, strict=True):
        chunk_vectors = vectors[offset : offset + len(kept)]
        offset += len(kept)
        if not text.strip():
            results.append(skipped("coherence", "the chunk is empty"))
            continue
        details: dict[str, object] = {
            "sentences": len(kept),
            "provider": embedder.provider,
            "model": embedder.model_id,
        }
        if len(original) > MAX_SENTENCES:
            details["truncated_to_sentences"] = MAX_SENTENCES
        results.append(ok("coherence", coherence_from_embeddings(chunk_vectors), **details))
    return results
