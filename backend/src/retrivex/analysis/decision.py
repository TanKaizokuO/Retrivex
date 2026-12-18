"""The one chunking decision function (F-ANL-04, D8), shared by analysis and suggestions.

Rules are evaluated in order and the first match wins (spec F-ANL-04). Differences from legacy:

* every method is an executable ``chunking.registry`` name (``hierarchical`` is mapped to
  ``heading_based``, rule id ``hierarchical_headings``);
* empty signals return the explicit ``insufficient_text`` rule (recursive 512/50), not rule 6;
* a ``support`` document type has its own rule (paragraph-shaped question and answer entries);
* confidence grows with the margin by which a signal passes its threshold.

Pure logic: no FastAPI or database imports.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

FORMULA_NOTE_THRESHOLD = 0.01
FORMULA_NOTE = "Formulas were detected, so chunk boundaries should not split an equation."
CORPUS_SIZES = ("small", "medium", "large")
SMALL_CORPUS_FILES = 100
MEDIUM_CORPUS_FILES = 1000


def corpus_size_band(file_count: int) -> str:
    """small below 100 files, medium below 1000, otherwise large (spec A.3)."""
    if file_count < SMALL_CORPUS_FILES:
        return "small"
    if file_count < MEDIUM_CORPUS_FILES:
        return "medium"
    return "large"


@dataclass(frozen=True)
class ChunkingDecision:
    method: str
    chunk_size: int
    overlap: int
    confidence: float
    reasons: tuple[str, ...]
    rule_id: str
    corpus_size: str | None = None

    @property
    def reasoning(self) -> str:
        return " ".join(self.reasons)

    def as_dict(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "chunk_size": self.chunk_size,
            "overlap": self.overlap,
            "confidence": self.confidence,
            "reasons": list(self.reasons),
            "reasoning": self.reasoning,
            "rule_id": self.rule_id,
            "corpus_size": self.corpus_size,
        }


def _margin_confidence(value: float, threshold: float) -> float:
    """0.6 at the threshold, rising to 0.95 when the value is double it or more."""
    if threshold <= 0:
        return 0.6
    margin = min(max((value - threshold) / threshold, 0.0), 1.0)
    return round(0.6 + 0.35 * margin, 2)


def _has_content(signals: Mapping[str, float]) -> bool:
    """False for empty signals: no words and every other value zero (totals excluded)."""
    if float(signals.get("total_words", 0)) > 0:
        return True
    return any(
        float(v) != 0 for k, v in signals.items() if k not in ("total_lines", "total_paragraphs")
    )


def decide_chunking(
    signals: Mapping[str, float],
    *,
    doc_type: str | None = None,
    corpus_size: str | None = None,
) -> ChunkingDecision:
    """The chunking advice for a document or corpus.

    ``signals`` may lack keys (read as 0). ``doc_type`` only matters for ``support``.
    ``corpus_size`` is carried through to the result (the rules do not depend on it).
    """

    def s(key: str) -> float:
        return float(signals.get(key, 0) or 0)

    def done(
        method: str, size: int, overlap: int, confidence: float, rule_id: str, *reasons: str
    ) -> ChunkingDecision:
        notes = list(reasons)
        if s("formula_ratio") > FORMULA_NOTE_THRESHOLD:
            notes.append(FORMULA_NOTE)
        return ChunkingDecision(
            method, size, overlap, confidence, tuple(notes), rule_id, corpus_size
        )

    if not _has_content(signals):
        return done(
            "recursive", 512, 50, 0.3, "insufficient_text",
            "There is not enough text to measure, so the default recursive 512/50 is used.",
        )  # fmt: skip
    if s("code_ratio") > 0.3:
        return done(
            "code_aware", 400, 0, _margin_confidence(s("code_ratio"), 0.3), "code_heavy",
            f"{s('code_ratio'):.0%} of lines are code, so code-aware chunks keep definitions.",
        )  # fmt: skip
    if doc_type == "support":
        return done(
            "paragraph", 400, 50, 0.7, "support_qa",
            "Support content is short question and answer entries, so paragraphs stay intact.",
        )  # fmt: skip
    if s("heading_depth") >= 3 and s("avg_paragraph_sentences") > 3:
        return done(
            "heading_based", 700, 100,
            _margin_confidence(s("avg_paragraph_sentences"), 3), "hierarchical_headings",
            f"Headings nest {s('heading_depth'):.0f} levels deep with long paragraphs, so sections "
            "are split on headings (the hierarchical rule maps to heading_based).",
        )  # fmt: skip
    if s("heading_density") > 0.03 and s("avg_paragraph_sentences") > 2:
        return done(
            "heading_based", 600, 75, _margin_confidence(s("heading_density"), 0.03), "headings",
            "Clear headings with multi-sentence paragraphs, so sections follow the headings.",
        )  # fmt: skip
    if s("question_density") > 0.05:
        return done(
            "sentence_window", 300, 40, _margin_confidence(s("question_density"), 0.05),
            "questions",
            "Many lines are questions, so small sentence windows keep each answer close.",
        )  # fmt: skip
    if s("avg_sentence_length") > 25:
        return done(
            "semantic", 400, 80, _margin_confidence(s("avg_sentence_length"), 25), "long_sentences",
            "Sentences are long and dense, so chunks are split where the meaning shifts.",
        )  # fmt: skip
    if s("avg_paragraph_sentences") < 3 and s("avg_sentence_length") < 15:
        return done(
            "sentence_window", 256, 30, 0.6, "short_text",
            "Paragraphs and sentences are short, so sentence windows give precise matches.",
        )  # fmt: skip
    if s("table_ratio") > 0.1:
        return done(
            "recursive", 800, 100, _margin_confidence(s("table_ratio"), 0.1), "tables",
            "Tables are common, so larger recursive chunks keep rows together.",
        )  # fmt: skip
    return done(
        "recursive", 512, 50, 0.5, "default",
        "No strong structure was found, so the default recursive 512/50 is used.",
    )  # fmt: skip
