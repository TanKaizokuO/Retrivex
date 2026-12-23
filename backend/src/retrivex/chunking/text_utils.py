"""Span-based text helpers shared by the chunkers. Everything returns (start, end) offsets."""

import re

Span = tuple[int, int]

# Lower-case abbreviations (without the final period) that do not end a sentence.
_ABBREVIATIONS = frozenset(
    {
        "mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc", "inc", "ltd", "co", "corp",
        "no", "fig", "figs", "eq", "al", "approx", "dept", "est", "gen", "gov", "hon", "mt", "rev",
        "sen", "col", "lt", "capt", "sgt", "cf", "ca", "vol", "pp", "ed", "eds", "e.g", "i.e",
        "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
    }
)  # fmt: skip

_CLOSERS = "\"')]\u201d\u2019"
_OPENERS = "\"'(\u201c\u2018["
_TERMINATOR = re.compile(r"[.!?]+[" + re.escape(_CLOSERS) + "]*")
_BLANK_LINE = re.compile(r"\n[ \t\r\f\v]*\n\s*")


def _word_before(text: str, pos: int) -> str:
    """The run of non-space characters ending at ``pos`` (exclusive), without edge punctuation."""
    i = pos
    while i > 0 and not text[i - 1].isspace():
        i -= 1
    return text[i:pos].lstrip(_OPENERS).rstrip(".!?" + _CLOSERS)


def _ends_sentence(text: str, term_start: int, term_end: int, next_pos: int) -> bool:
    """Decide whether the terminator at [term_start, term_end) followed by space ends a sentence."""
    terminator = text[term_start:term_end]
    if next_pos >= len(text):
        return True
    nxt = text[next_pos]
    if "!" in terminator or "?" in terminator:
        return True
    # A period from here on.
    word = _word_before(text, term_start)
    if len(word) == 1 and word.isalpha() and word.isupper():
        return False  # an initial such as "J. Smith"
    if word.lower() in _ABBREVIATIONS:
        return False
    if nxt.islower():
        return False
    return not (word.isdigit() and nxt.isdigit())


def sentence_spans(text: str) -> list[Span]:
    """Split ``text`` into sentence spans (no whitespace at either edge, no gaps except whitespace).

    Handles abbreviations, initials, decimals and URLs (a period not followed by whitespace never
    splits). Blank lines always end a sentence. No spaCy.
    """
    n = len(text)
    spans: list[Span] = []
    # Process paragraph by paragraph so blank lines are hard boundaries.
    pieces: list[Span] = []
    pos = 0
    for m in _BLANK_LINE.finditer(text):
        pieces.append((pos, m.start()))
        pos = m.end()
    pieces.append((pos, n))
    for lo, hi in pieces:
        start = lo
        for m in _TERMINATOR.finditer(text, lo, hi):
            end = m.end()
            if end < hi and not text[end].isspace():
                continue  # "3.14", "example.com", "e.g.x"
            nxt = end
            while nxt < hi and text[nxt].isspace():
                nxt += 1
            if _ends_sentence(text, m.start(), end, nxt if nxt < hi else n):
                _append_trimmed(text, spans, start, end)
                start = nxt
        _append_trimmed(text, spans, start, hi)
    return spans


def _append_trimmed(text: str, spans: list[Span], start: int, end: int) -> None:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    if start < end:
        spans.append((start, end))


def paragraph_spans(text: str) -> list[Span]:
    """Paragraph spans split on blank lines, trimmed of surrounding whitespace."""
    spans: list[Span] = []
    pos = 0
    for m in _BLANK_LINE.finditer(text):
        _append_trimmed(text, spans, pos, m.start())
        pos = m.end()
    _append_trimmed(text, spans, pos, len(text))
    return spans


def trim_span(text: str, start: int, end: int) -> Span | None:
    """``(start, end)`` without edge whitespace, or None when only whitespace remains."""
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return (start, end) if start < end else None


def apply_overlap(text: str, bases: list[Span], overlap: int) -> list[Span]:
    """Extend each base span backwards by up to ``overlap`` characters (word-boundary snapped).

    Base spans must be non-overlapping, ascending and at most ``size - overlap`` long, so the
    extended chunks stay within ``size``. The new start moves forward to the next word start
    (never past the base start) so chunks do not begin mid-word; only unbroken text is cut raw.
    Starts stay strictly increasing.
    """
    if overlap <= 0 or len(bases) < 2:
        return list(bases)
    out: list[Span] = [bases[0]]
    prev_start = bases[0][0]
    for base_start, base_end in bases[1:]:
        start = max(base_start - overlap, 0)
        # Snap forward to a word start unless the cut already falls on one.
        if 0 < start < base_start and not text[start - 1].isspace():
            i = start
            while i < base_start and not text[i].isspace():
                i += 1
            if i < base_start:  # there is a blank: start at the next word, at latest the base
                while i < base_start and text[i].isspace():
                    i += 1
                start = i
        start = min(max(start, prev_start + 1), base_start)
        out.append((start, base_end))
        prev_start = start
    return out


def trim_lines(text: str, start: int, end: int) -> Span | None:
    """Like `trim_span` but keeps the indentation of the first non-blank line (for code)."""
    while end > start and text[end - 1].isspace():
        end -= 1
    if start >= end:
        return None
    line_start = start
    pos = start
    while pos < end and text[pos].isspace():
        if text[pos] == "\n":
            line_start = pos + 1
        pos += 1
    return (line_start, end) if pos < end else None
