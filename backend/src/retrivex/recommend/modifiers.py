"""Profile-based chunking modifiers (F-SUG-04), applied in the spec's fixed order.

``metrics`` are the document-profile values the content signals do not carry (see
``analysis.profile.profile_metrics``). Two changes from the spec: a ``code_aware`` choice is never
replaced or made smaller (splitting code on its ``#`` comment "headings", or in smaller pieces,
breaks definitions), and the overlap never exceeds a quarter of the chunk size.

``total_words`` is the word total of everything analysed together (one text or a whole corpus):
the short-text shrink is for an index with only a handful of chunks to choose from. A short file in
a larger corpus keeps the normal size. Pure: no FastAPI or database imports.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

# Bumped when a rule changes what gets recommended; calibration results record it.
RULES_REVISION = 2
REPETITION_THRESHOLD = 0.3
DENSITY_THRESHOLD = 2000
SHORT_DOCUMENT_WORDS = 500
MIN_CHUNK_SIZE = 100
MAX_OVERLAP_SHARE = 0.25

REPETITION_WARNING = (
    "Repetition score above 0.3: semantic chunking is used to group repeated passages."
)
STRUCTURE_WARNING = "Tables may be fragmented."
SHORT_WARNING = "Very little text (under 500 words in total): chunks are made smaller."


@dataclass(frozen=True)
class Modified:
    method: str
    chunk_size: int
    overlap: int
    notes: tuple[str, ...] = ()  # one sentence per modifier that applied
    warnings: tuple[str, ...] = ()
    method_rule: str | None = None  # the modifier that replaced the method


def apply_modifiers(
    method: str, chunk_size: int, overlap: int, metrics: Mapping[str, Any] | None
) -> Modified:
    """The adjusted chunking. Without metrics, or for a document with no words, nothing changes."""
    words = float((metrics or {}).get("total_words", 0) or 0)
    if metrics is None or words <= 0:
        return Modified(method, chunk_size, overlap)
    notes: list[str] = []
    warnings: list[str] = []
    rule: str | None = None
    size = chunk_size
    protected = method == "code_aware"

    repetition = float(metrics.get("repetition_score", 0) or 0)
    if repetition > REPETITION_THRESHOLD and not protected:
        if method != "semantic":
            method, rule = "semantic", "modifier_repetition"
        notes.append(f"Repetition score {repetition:g} is above 0.3, so chunks are semantic.")
        warnings.append(REPETITION_WARNING)
    if metrics.get("has_complex_structure") and not protected:
        if method != "heading_based":
            method, rule = "heading_based", "modifier_complex_structure"
        notes.append("Many headings and tables, so chunks follow the headings.")
        warnings.append(STRUCTURE_WARNING)
    density = float(metrics.get("content_density", 0) or 0)
    if density > DENSITY_THRESHOLD:
        size += 100
        notes.append(f"Dense paragraphs ({density:g} characters), so chunks are 100 larger.")
    if metrics.get("language_complexity") == "complex":
        overlap = int(overlap + size * 0.05)
        notes.append("Complex language, so the overlap is larger.")
    if words < SHORT_DOCUMENT_WORDS and not protected:
        size = max(MIN_CHUNK_SIZE, size - 200)
        notes.append("The text is under 500 words in total, so chunks are smaller.")
        warnings.append(SHORT_WARNING)
    overlap = min(overlap, int(size * MAX_OVERLAP_SHARE))
    return Modified(method, size, overlap, tuple(notes), tuple(warnings), rule)
