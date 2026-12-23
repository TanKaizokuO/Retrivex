"""Base strategy suggestions (F-SUG-03, F-SUG-04, F-SUG-06): a primary and two alternatives.

The primary is the engine's recommendation for the profile, so this endpoint cannot disagree with
``/recommend`` (one decision function, D8). The base rule table below drives the alternatives: what
the advice would be if the document were of another type, ranked by how relevant that type is to the
measured profile. The table covers every ``analysis.classify.DOC_TYPES`` entry. Pure.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from retrivex.analysis.classify import DOC_TYPES
from retrivex.recommend import engine
from retrivex.recommend.modifiers import apply_modifiers
from retrivex.recommend.stages import Inputs, ranked_embeddings, select_reranking, select_retrieval
from retrivex.recommend.vocabulary import Vocabulary, is_real_embedder

ALTERNATIVES = 2
ALTERNATIVE_CONFIDENCE_FACTOR = 0.8
# F-SUG-03/04 advise by document type; R4 found no support for that over the default.
NOT_SUPPORTED_NOTE = (
    "Our benchmark does not support this advice by document type over the default: try it on your "
    "own questions."
)


@dataclass(frozen=True)
class BaseRule:
    """A row of the spec's table A-SUG-1. Sizes and overlap are characters here."""

    method: str
    min_size: int
    max_size: int
    overlap_share: float
    embedding_type: str
    confidence: float

    @property
    def size(self) -> int:
        return (self.min_size + self.max_size) // 2

    @property
    def overlap(self) -> int:
        return int(self.size * self.overlap_share)


# `support` and `technical` are not in the spec table; their rows are ours.
BASE_RULES: dict[str, BaseRule] = {
    "general": BaseRule("recursive", 500, 500, 0.10, "general", 0.75),
    "legal": BaseRule("semantic", 400, 600, 0.15, "legal", 0.85),
    "financial": BaseRule("semantic", 300, 500, 0.25, "general", 0.81),
    "support": BaseRule("paragraph", 300, 500, 0.125, "support", 0.78),
    "medical": BaseRule("paragraph", 300, 500, 0.20, "general", 0.82),
    "technical": BaseRule("heading_based", 500, 700, 0.125, "technical", 0.78),
    "academic": BaseRule("heading_based", 500, 700, 0.15, "scientific", 0.83),
    "code": BaseRule("code_aware", 500, 800, 0.10, "code", 0.80),
}


def base_rule(doc_type: str) -> BaseRule:
    """The row for a document type; an unknown type uses the general rule."""
    return BASE_RULES.get(doc_type, BASE_RULES["general"])


def relevance(signals: Mapping[str, float], metrics: Mapping[str, Any]) -> dict[str, float]:
    """How relevant each document type is to the measured profile (higher is more relevant)."""

    def s(key: str) -> float:
        return float(signals.get(key, 0) or 0)

    blocks = float(metrics.get("code_block_count", 0) or 0) > 0
    structured = bool(metrics.get("has_complex_structure"))
    hard = metrics.get("language_complexity") == "complex"
    long_sentences = min(s("avg_sentence_length") / 25, 1.0)
    scores = {
        "general": 0.5,
        "legal": 0.2 * hard + 0.2 * long_sentences + s("cross_ref_ratio"),
        "financial": s("table_ratio"),
        "support": s("question_density") + 0.1 * (1.0 - long_sentences),
        "medical": 0.1 * long_sentences,
        "technical": 0.3 * min(s("heading_density") / 0.03, 1.0) + 0.2 * blocks,
        "academic": 0.3 * structured + 0.2 * hard + min(s("formula_ratio") * 5, 0.2),
        "code": 0.4 * blocks + s("code_ratio"),
    }
    return {t: round(float(scores[t]), 4) for t in DOC_TYPES}


def _alternative(
    vocab: Vocabulary,
    inputs: Inputs,
    doc_type: str,
    metrics: Mapping[str, Any],
    score: float,
) -> dict[str, Any]:
    rule = BASE_RULES[doc_type]
    changed = apply_modifiers(rule.method, rule.size, rule.overlap, metrics)
    method = changed.method
    warnings = list(changed.warnings)
    if not vocab.is_available("chunking", method):
        warnings.append(f"{method} cannot run here, so recursive is used.")
        method = "recursive"
    ranked = ranked_embeddings(
        Inputs(
            doc_type=rule.embedding_type,
            budget=inputs.budget,
            default_embedding=inputs.default_embedding,
        ),
        vocab,
    )
    model = ranked[0][0] if ranked else inputs.default_embedding
    typed = Inputs(
        doc_type=doc_type,
        corpus_size=inputs.corpus_size,
        priority=inputs.priority,
        budget=inputs.budget,
        signals=inputs.signals,
        has_gpu=inputs.has_gpu,
        has_metadata=inputs.has_metadata,
        query_type=inputs.query_type,
        default_embedding=inputs.default_embedding,
        real_embedder=is_real_embedder(model),
        embedder=model,
    )
    reasoning = [
        f"Base rule for {doc_type} documents: {method} {changed.chunk_size}/{changed.overlap}.",
        *changed.notes,
        NOT_SUPPORTED_NOTE,
    ]
    return {
        "doc_type": doc_type,
        "chunking_method": method,
        "chunk_size": changed.chunk_size,
        "chunk_overlap": changed.overlap,
        "embedding_model": model,
        "retrieval_strategy": select_retrieval(typed, vocab).primary.id,
        "reranker": select_reranking(typed, vocab).primary.id,
        "confidence": round(rule.confidence * ALTERNATIVE_CONFIDENCE_FACTOR, 2),
        "reasoning": " ".join(reasoning),
        "warnings": warnings,
        "relevance": score,
    }


def suggest(
    vocab: Vocabulary,
    *,
    signals: Mapping[str, float],
    metrics: Mapping[str, Any],
    doc_type: str = "general",
    **requirements: Any,
) -> dict[str, Any]:
    """``requirements`` are the keyword arguments of ``engine.recommend``."""
    rec = engine.recommend(
        vocab, signals=signals, metrics=metrics, doc_type=doc_type, **requirements
    )
    chunking = rec.stages["chunking"]
    primary = {
        "doc_type": doc_type,
        "chunking_method": chunking.primary.id,
        "chunk_size": chunking.primary.params["chunk_size"],
        "chunk_overlap": chunking.primary.params["overlap"],
        "embedding_model": rec.stages["embedding"].primary.id,
        "retrieval_strategy": rec.stages["retrieval"].primary.id,
        "reranker": rec.stages["reranking"].primary.id,
        "confidence": rec.overall_confidence,
        "reasoning": " ".join(chunking.primary.reasons),
        "warnings": list(chunking.extra.get("warnings", [])),
        "relevance": None,
    }
    scores = relevance(signals, metrics)
    own = doc_type if doc_type in BASE_RULES else "general"
    ranked = sorted((t for t in DOC_TYPES if t != own), key=lambda t: -scores[t])
    return {
        "primary": primary,
        "alternatives": [
            _alternative(vocab, rec.inputs, t, metrics, scores[t]) for t in ranked[:ALTERNATIVES]
        ],
        "recommendation": rec.as_dict(),
    }
