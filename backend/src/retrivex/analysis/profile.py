"""The document profiler (F-SUG-01, F-SUG-02): a fast, regex and counting profile of raw text.

No LLM. Shares its line rules (headings, tables, lists, code) and the classifier with the
analysis signals, so there is one definition of each. Pure logic.
"""

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from retrivex.analysis.classify import classify
from retrivex.analysis.signals import (
    compute_signals,
    is_heading_line,
    is_list_item,
    is_table_row,
    words_of,
)
from retrivex.chunking.text_utils import paragraph_spans, sentence_spans

MAX_PROFILE_CHARS = 500_000
SHINGLE = 5

_STOP_WORDS_TEXT = """
a about above after again against all also am an and any are aren't as at be because
been before being below between both but by can can't cannot could couldn't did didn't
do does doesn't doing don't down during each few for from further had hadn't has hasn't
have haven't having he he'd he'll he's her here here's hers herself him himself his how
how's however i i'd i'll i'm i've if in into is isn't it it's its itself just let's me
more most mustn't my myself no nor not now of off on once only or other ought our ours
ourselves out over own same shan't she she'd she'll she's should shouldn't so some such
than that that's the their theirs them themselves then there there's these they they'd
they'll they're they've this those through to too under until up upon us very was wasn't
we we'd we'll we're we've were weren't what what's when when's where where's which while
who who's whom why why's will with won't would wouldn't you you'd you'll you're you've
your yours yourself yourselves also may might shall within without among per via using
used use one two three
"""
STOP_WORDS = frozenset(_STOP_WORDS_TEXT.split())

_FENCE = re.compile(r"^\s*(?:```|~~~)")
_INDENTED = re.compile(r"^ {4,}\S|^\t\S")


class TextTooLarge(ValueError):
    """The text is longer than ``MAX_PROFILE_CHARS``."""


def _runs(flags: list[bool]) -> int:
    count = 0
    previous = False
    for flag in flags:
        if flag and not previous:
            count += 1
        previous = flag
    return count


def _indented_runs(lines: list[str], fenced: list[bool], minimum: int = 4) -> int:
    count = 0
    run = 0
    for line, in_fence in zip(lines, fenced, strict=True):
        if not in_fence and _INDENTED.match(line):
            run += 1
            if run == minimum:
                count += 1
        else:
            run = 0
    return count


@dataclass(frozen=True)
class TextStats:
    """The structure counts of one text (no size cap: documents may exceed the profiler's)."""

    chars: int
    words: tuple[str, ...]
    sentences: int
    paragraphs: int
    headings: int
    tables: int
    lists: int
    code_blocks: int
    repetition: float

    @property
    def has_complex_structure(self) -> bool:
        return self.tables + self.headings > 5


def text_stats(text: str) -> TextStats:
    lines = text.splitlines()
    words = words_of(text)
    fenced: list[bool] = []
    in_fence = False
    fence_markers = 0
    for line in lines:
        if _FENCE.match(line):
            in_fence = not in_fence
            fence_markers += 1
            fenced.append(True)
        else:
            fenced.append(in_fence)
    lowered = [w.lower() for w in words]
    if len(lowered) >= SHINGLE:
        shingles = [
            hash(tuple(lowered[i : i + SHINGLE])) for i in range(len(lowered) - SHINGLE + 1)
        ]
        repetition = round((len(shingles) - len(set(shingles))) / len(shingles), 4)
    else:
        repetition = 0.0
    return TextStats(
        chars=len(text),
        words=tuple(words),
        sentences=len(sentence_spans(text)) if words else 0,
        paragraphs=max(len(paragraph_spans(text)), 1),
        headings=sum(
            1 for line, f in zip(lines, fenced, strict=True) if not f and is_heading_line(line)
        ),
        tables=_runs([is_table_row(line) for line in lines]),
        lists=_runs([is_list_item(line) for line in lines]),
        code_blocks=fence_markers // 2 + _indented_runs(lines, fenced),
        repetition=repetition,
    )


def _complexity(avg_sentence: float) -> str:
    if avg_sentence < 15:
        return "simple"
    return "moderate" if avg_sentence <= 25 else "complex"


def profile_metrics(texts: Sequence[str]) -> dict[str, Any]:
    """The values the recommendation modifiers read (F-SUG-04), for one text or a corpus.

    For a corpus the repetition score is the word-weighted mean, and the structure is complex when
    documents holding more than half of the words are complex. One text gives the profiler's
    values."""
    stats = [text_stats(t) for t in texts]
    words = sum(len(s.words) for s in stats)
    sentences = sum(s.sentences for s in stats)
    paragraphs = sum(s.paragraphs for s in stats)
    weight = max(words, 1)
    complex_words = sum(len(s.words) for s in stats if s.has_complex_structure)
    return {
        "total_words": words,
        "repetition_score": round(sum(s.repetition * len(s.words) for s in stats) / weight, 4),
        "has_complex_structure": complex_words * 2 > words,
        "content_density": round(sum(s.chars for s in stats) / max(paragraphs, 1), 2),
        "language_complexity": _complexity(round(words / sentences, 2) if sentences else 0.0),
        "code_block_count": sum(s.code_blocks for s in stats),
    }


def profile_text(
    text: str,
    doc_type: str | None = None,
    *,
    enable_nli: bool = False,
) -> dict[str, Any]:
    """The profile of ``text``. ``doc_type`` given by the caller wins; otherwise it is classified
    (``doc_type_source`` says which, ``doc_type_confidence`` how sure the classifier was)."""
    if len(text) > MAX_PROFILE_CHARS:
        raise TextTooLarge(f"Text is longer than {MAX_PROFILE_CHARS} characters")
    stats = text_stats(text)
    signals = compute_signals(text)
    words, paragraphs = stats.words, stats.paragraphs
    total_words = len(words)
    lowered = [w.lower() for w in words]
    diversity = round(len(set(lowered)) / total_words, 4) if total_words else 0.0
    avg_sentence = round(total_words / stats.sentences, 2) if stats.sentences else 0.0
    topics = Counter(w for w in lowered if len(w) >= 4 and not w.isdigit() and w not in STOP_WORDS)

    if doc_type is not None and doc_type.strip():
        resolved, confidence, source = doc_type.strip(), None, "caller"
    else:
        found = classify(text, signals, enable_nli=enable_nli)
        resolved, confidence, source = found.doc_type, found.confidence, found.source
    return {
        "doc_type": resolved,
        "doc_type_confidence": confidence,
        "doc_type_source": source,
        "total_chars": len(text),
        "total_words": total_words,
        "avg_sentence_length": avg_sentence,
        "total_paragraphs": paragraphs,
        "avg_paragraph_length": round(total_words / paragraphs, 2),
        "vocabulary_diversity": diversity,
        "heading_count": stats.headings,
        "table_count": stats.tables,
        "code_block_count": stats.code_blocks,
        "list_count": stats.lists,
        "has_complex_structure": stats.has_complex_structure,
        "content_density": round(len(text) / paragraphs, 2) if text else 0.0,
        "repetition_score": stats.repetition,
        "language_complexity": _complexity(avg_sentence),
        "top_topics": [w for w, _ in topics.most_common(10)],
        "content_signals": signals,
    }
