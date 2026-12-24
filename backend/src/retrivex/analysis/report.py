"""Assemble analysis results from text (F-ANL-05): one file, a set of files, or a project.

Pure and synchronous (CPU bound; callers run it in a worker thread). No FastAPI or database
imports; ``analysis.service`` loads the texts and stores the result.
"""

import hashlib
import json
import logging
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from retrivex.analysis.classify import Classification, classify
from retrivex.analysis.decision import ChunkingDecision, corpus_size_band, decide_chunking
from retrivex.analysis.profile import profile_metrics
from retrivex.analysis.signals import CODE_THRESHOLD_FLAG, compute_signals, merge_signals, words_of
from retrivex.recommend import engine
from retrivex.recommend.choices import brief, choices_from
from retrivex.recommend.vocabulary import Vocabulary

logger = logging.getLogger(__name__)

PRIORITIES = ("accuracy", "speed", "cost")
BUDGETS = ("free", "low", "moderate", "high", "unlimited")
DEFAULT_PRIORITY = "accuracy"
DEFAULT_BUDGET = "moderate"
SAMPLE_CHARS = 2000
LONG_WORD_CHARS = 12
NO_TEXT_MESSAGE = "No text could be extracted from this file"


@dataclass(frozen=True)
class Source:
    """One file to analyse: its text, or the reason it has none."""

    name: str
    text: str = ""
    error: str | None = None
    limited: bool = False  # the error is a resource cap, not the file's content

    def renamed(self, name: str) -> "Source":
        return Source(name, self.text, self.error, self.limited)


def structure_of(signals: Mapping[str, float]) -> dict[str, Any]:
    paragraphs = max(float(signals.get("total_paragraphs", 1)), 1.0)
    return {
        "has_headings": float(signals.get("heading_density", 0)) > 0,
        "has_tables": float(signals.get("table_ratio", 0)) > 0,
        "has_code_blocks": float(signals.get("code_ratio", 0)) > CODE_THRESHOLD_FLAG,
        "hierarchy_depth": int(signals.get("heading_depth", 0)),
        "avg_paragraph_length": round(float(signals.get("total_words", 0)) / paragraphs, 1),
    }


def density_of(text: str, signals: Mapping[str, float]) -> dict[str, Any]:
    """Sentence length, plus vocabulary richness and long-word share over the first 2000 chars."""
    words = [w.lower() for w in words_of(text[:SAMPLE_CHARS])]
    richness = round(len(set(words)) / len(words), 4) if words else 0.0
    long_share = (
        round(sum(1 for w in words if len(w) > LONG_WORD_CHARS) / len(words), 4) if words else 0.0
    )
    return {
        "avg_sentence_length": float(signals.get("avg_sentence_length", 0)),
        "vocabulary_richness": richness,
        "technical_term_density": long_share,
    }


def recommended_config(recommendation: Mapping[str, Any]) -> dict[str, Any]:
    """The chunking and embedding picks of a successful recommendation."""
    stages = recommendation["stages"]
    chunking = stages["chunking"]["primary"]
    return {
        "chunking_method": chunking["params"]["method"],
        "chunk_size": chunking["params"]["chunk_size"],
        "chunk_overlap": chunking["params"]["overlap"],
        "embedding_model": stages["embedding"]["primary"]["id"],
        "confidence": chunking["confidence"],
        "rule_id": chunking["rule_id"],
    }


def _picks(
    recommendation: Mapping[str, Any], decision: ChunkingDecision, embedding_model: str
) -> dict[str, Any]:
    """`reasoning`, `recommended_config` and `choices`, all from the recommendation's primaries so
    that one result never names two chunk sizes. The plain decision is used only when the
    recommendation failed."""
    if recommendation["status"] == "ok":
        reasoning = " ".join(recommendation["stages"]["chunking"]["primary"]["reasons"])
        config = recommended_config(recommendation)
    else:
        reasoning = decision.reasoning
        config = {
            "chunking_method": decision.method,
            "chunk_size": decision.chunk_size,
            "chunk_overlap": decision.overlap,
            "embedding_model": embedding_model,
            "confidence": decision.confidence,
            "rule_id": decision.rule_id,
        }
    return {
        "reasoning": reasoning,
        "recommended_config": config,
        "choices": choices_from(recommendation),
    }


def pipeline_recommendation(
    texts: Sequence[str],
    signals: Mapping[str, float],
    *,
    doc_type: str,
    corpus_size: str,
    file_count: int,
    priority: str,
    budget: str,
    vocabulary: Vocabulary,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """(the recommender's output for the analysed text, the profile metrics it used). A failure
    here never fails the analysis: the recommendation says ``failed`` and the metrics are None."""
    try:
        metrics = profile_metrics(texts)
        recommendation = engine.recommend(
            vocabulary,
            signals=signals,
            metrics=metrics,
            doc_type=doc_type,
            corpus_size=corpus_size,
            priority=priority,
            budget=budget,
        ).as_dict()
    except (ArithmeticError, AttributeError, LookupError, TypeError, ValueError) as exc:
        logger.warning("pipeline recommendation failed", extra={"error_type": type(exc).__name__})
        return {"status": "failed", "error": "The pipeline recommendation could not be built"}, None
    return {**recommendation, "file_count": file_count}, metrics


def _classification_out(c: Classification) -> dict[str, Any]:
    return c.as_dict()


def analyze_text(
    name: str,
    text: str,
    *,
    enable_nli: bool = False,
    vocabulary: Vocabulary,
    corpus_size: str = "small",
    file_count: int = 1,
    priority: str = DEFAULT_PRIORITY,
    budget: str = DEFAULT_BUDGET,
) -> dict[str, Any]:
    """The analysis result of one text (the ``/analyze`` response)."""
    signals = compute_signals(text)
    classification = classify(text, signals, enable_nli=enable_nli)
    decision = decide_chunking(signals, doc_type=classification.doc_type, corpus_size=corpus_size)
    embedding_model = vocabulary.settings.default_embedding_model
    recommendation, metrics = pipeline_recommendation(
        [text],
        signals,
        doc_type=classification.doc_type,
        corpus_size=corpus_size,
        file_count=file_count,
        priority=priority,
        budget=budget,
        vocabulary=vocabulary,
    )
    return {
        "filename": name,
        "status": "ok",
        "error": None,
        "document_type": classification.doc_type,
        "confidence_score": classification.confidence,
        "classification": _classification_out(classification),
        **_picks(recommendation, decision, embedding_model),
        "content_signals": signals,
        "structure": structure_of(signals),
        "density": density_of(text, signals),
        "pipeline_recommendation": recommendation,
        "profile_metrics": metrics,
    }


def failed_file(name: str, error: str) -> dict[str, Any]:
    return {
        "filename": name,
        "status": "failed",
        "error": error,
        "document_type": None,
        "confidence_score": None,
        "classification": None,
        "reasoning": None,
        "recommended_config": None,
        "choices": None,
        "content_signals": {},
        "structure": None,
        "density": None,
        "pipeline_recommendation": None,
    }


def _corpus_file(result: dict[str, Any]) -> dict[str, Any]:
    """A file of a corpus result: the recommendation cut to its status and confidence, and no
    profile metrics (the corpus result carries both in full)."""
    short = {key: value for key, value in result.items() if key != "profile_metrics"}
    short["pipeline_recommendation"] = brief(result["pipeline_recommendation"])
    return short


def _fingerprint(signals: Mapping[str, float], doc_type: str) -> str:
    payload = json.dumps({"signals": dict(signals), "doc_type": doc_type}, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def analyze_corpus(
    sources: Sequence[Source],
    *,
    enable_nli: bool = False,
    vocabulary: Vocabulary,
    file_count: int | None = None,
    priority: str = DEFAULT_PRIORITY,
    budget: str = DEFAULT_BUDGET,
) -> dict[str, Any]:
    """Per-file analysis plus the merged corpus result.

    ``file_count`` is the real size of the corpus (defaults to the number of sources) and selects
    the corpus-size band. ``status`` is ``ok``, ``partial`` (some files failed) or ``failed`` (no
    file had text). The document type is the type holding the most words; ties go to the file
    seen first. Merging depends only on the files and their order.
    """
    total = file_count if file_count is not None else len(sources)
    size = corpus_size_band(total)
    files: list[dict[str, Any]] = []
    for source in sources:
        if source.error is not None:
            files.append(failed_file(source.name, source.error))
        elif not source.text.strip():
            files.append(failed_file(source.name, NO_TEXT_MESSAGE))
        else:
            result_of_file = analyze_text(
                source.name,
                source.text,
                enable_nli=enable_nli,
                vocabulary=vocabulary,
                corpus_size=size,
                file_count=total,
                priority=priority,
                budget=budget,
            )
            files.append(_corpus_file(result_of_file))
    ok = [f for f in files if f["status"] == "ok"]
    failed = len(files) - len(ok)
    result: dict[str, Any] = {
        "status": "failed" if not ok else ("partial" if failed else "ok"),
        "file_count": total,
        "analyzed_count": len(ok),
        "failed_count": failed,
        "corpus_size": size,
        "priority": priority,
        "budget": budget,
        "analyzed_at": datetime.now(UTC).isoformat(),
        "files": files,
    }
    if not ok:
        result.update(
            document_type=None,
            confidence_score=None,
            classification=None,
            reasoning=None,
            recommended_config=None,
            choices=None,
            content_signals={},
            structure=None,
            density=None,
            pipeline_recommendation=None,
            profile_metrics=None,
            corpus_fingerprint=None,
            error="No file could be analysed",
        )
        return result

    merged = merge_signals([f["content_signals"] for f in ok])
    words: Counter[str] = Counter()
    confidence_weight: dict[str, float] = {}
    for f in ok:
        w = float(f["content_signals"].get("total_words", 0)) or 1.0
        words[f["document_type"]] += int(w)
        confidence_weight[f["document_type"]] = confidence_weight.get(
            f["document_type"], 0.0
        ) + w * float(f["confidence_score"])
    doc_type = max(words, key=lambda t: (words[t], -[f["document_type"] for f in ok].index(t)))
    confidence = round(confidence_weight[doc_type] / words[doc_type], 2)
    decision = decide_chunking(merged, doc_type=doc_type, corpus_size=size)
    merged_density = density_of(
        " ".join(s.text[:SAMPLE_CHARS] for s in sources if s.error is None), merged
    )
    embedding_model = vocabulary.settings.default_embedding_model
    recommendation, metrics = pipeline_recommendation(
        [s.text for s in sources if s.error is None and s.text.strip()],
        merged,
        doc_type=doc_type,
        corpus_size=size,
        file_count=total,
        priority=priority,
        budget=budget,
        vocabulary=vocabulary,
    )
    result.update(
        document_type=doc_type,
        confidence_score=confidence,
        classification={
            "doc_type": doc_type,
            "confidence": confidence,
            "source": "corpus_vote",
            "rule": "most_words",
            "matched": [],
            "nli_error": None,
        },
        **_picks(recommendation, decision, embedding_model),
        content_signals=merged,
        structure=structure_of(merged),
        density=merged_density,
        pipeline_recommendation=recommendation,
        profile_metrics=metrics,
        corpus_fingerprint=_fingerprint(merged, doc_type),
        error=None,
    )
    return result
