"""Heading and fenced-code detection shared by heading_based, code_aware and contextual.

Pure functions over ``str`` returning offsets. Heading-like lines inside fenced code blocks are
not headings (the legacy gap in F-CHK-07 is fixed).
"""

import re
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from retrivex.chunking.text_utils import Span

_LINE = re.compile(r"[^\n]*\n|[^\n]+")
# These two match greedily to the end of the line and are trimmed with string methods: a lazy
# group followed by `[ \t]*$` retries at every blank, which is quadratic on a long run of spaces.
_FENCE_OPEN = re.compile(r"^ {0,3}(`{3,}|~{3,})([^\n]*)$")
_ATX = re.compile(r"^ {0,3}(#{1,6})[ \t]+([^\n]*)$")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
_NOT_SETEXT_TEXT = re.compile(r"^\s*(?:[-*+]\s|>|\||\d+[.)]\s|#)")
MAX_TITLE_CHARS = 200


@dataclass(frozen=True, slots=True)
class Heading:
    start: int  # first character of the heading line (the text line for setext)
    end: int  # end of the heading block (after the underline for setext), no newline
    level: int
    title: str


@dataclass(frozen=True, slots=True)
class FencedBlock:
    start: int  # start of the opening fence line
    end: int  # end of the closing fence line without its newline (end of text when unclosed)
    language: str | None
    closed: bool


def _lines(text: str) -> list[tuple[int, int, str]]:
    """(start, end_without_newline, content_without_newline_or_cr) for every line."""
    out: list[tuple[int, int, str]] = []
    for m in _LINE.finditer(text):
        start = m.start()
        end = m.end()
        if text[end - 1 : end] == "\n":
            end -= 1
        content = text[start:end]
        out.append((start, end, content.removesuffix("\r")))
    return out


def find_fenced_blocks(text: str) -> list[FencedBlock]:
    """Fenced code blocks (backtick and tilde fences). An unclosed fence runs to the end."""
    blocks: list[FencedBlock] = []
    open_start = -1
    marker = ""
    language: str | None = None
    lines = _lines(text)
    for start, end, content in lines:
        if open_start < 0:
            m = _FENCE_OPEN.match(content)
            if m is not None and not (m.group(1)[0] == "`" and "`" in m.group(2)):
                open_start, marker = start, m.group(1)
                language = (m.group(2).strip(" \t").split() or [None])[0]
            continue
        if re.match(rf"^ {{0,3}}{re.escape(marker[0])}{{{len(marker)},}}[ \t]*$", content):
            blocks.append(FencedBlock(open_start, end, language, closed=True))
            open_start = -1
    if open_start >= 0:
        last_end = lines[-1][1] if lines else len(text)
        blocks.append(FencedBlock(open_start, last_end, language, closed=False))
    return blocks


def _in_blocks(pos: int, starts: Sequence[int], blocks: Sequence[FencedBlock]) -> bool:
    i = bisect_right(starts, pos) - 1
    return i >= 0 and pos <= blocks[i].end


def _atx_title(body: str) -> str:
    """The title of an ATX heading, without a closing `#` run that follows a blank."""
    title = body.rstrip(" \t")
    head = title.rstrip("#")
    if head != title and head.endswith((" ", "\t")):
        title = head
    return title.strip()


def find_headings(text: str, given: Sequence[dict[str, Any]] | None = None) -> list[Heading]:
    """Markdown ATX and setext headings outside fenced code, in document order.

    ``given`` is the extraction metadata ``headings=[{text, level, start}]`` (PDF); when it holds
    at least one usable entry it replaces the Markdown scan.
    """
    if given:
        found = _from_metadata(text, given)
        if found:
            return found
    blocks = find_fenced_blocks(text)
    block_starts = [b.start for b in blocks]
    lines = _lines(text)
    out: list[Heading] = []
    prev: tuple[int, int, str] | None = None  # previous plain text line (setext candidate)
    for start, end, content in lines:
        if _in_blocks(start, block_starts, blocks):
            prev = None
            continue
        atx = _ATX.match(content)
        if atx is not None:
            title = _atx_title(atx.group(2))
            out.append(Heading(start, end, len(atx.group(1)), title[:MAX_TITLE_CHARS]))
            prev = None
            continue
        underline = _SETEXT.match(content)
        if (
            underline is not None
            and len(content.strip()) >= 2
            and prev is not None
            and not _NOT_SETEXT_TEXT.match(prev[2])
        ):
            level = 1 if underline.group(1)[0] == "=" else 2
            out.append(Heading(prev[0], end, level, prev[2].strip()[:MAX_TITLE_CHARS]))
            prev = None
            continue
        prev = (start, end, content) if content.strip() else None
    return out


def _from_metadata(text: str, given: Sequence[dict[str, Any]]) -> list[Heading]:
    out: list[Heading] = []
    seen: set[int] = set()
    for item in given:
        start, level, title = item.get("start"), item.get("level"), item.get("text")
        if not (isinstance(start, int) and isinstance(level, int) and isinstance(title, str)):
            continue
        if not 0 <= start < len(text) or start in seen:
            continue
        seen.add(start)
        newline = text.find("\n", start)
        end = len(text) if newline < 0 else newline
        out.append(Heading(start, end, max(1, min(level, 6)), title.strip()[:MAX_TITLE_CHARS]))
    out.sort(key=lambda h: h.start)
    return out


def heading_paths(headings: Sequence[Heading]) -> list[list[str]]:
    """The path (titles from the top level down) in effect at each heading, inclusive."""
    stack: list[Heading] = []
    paths: list[list[str]] = []
    for h in headings:
        while stack and stack[-1].level >= h.level:
            stack.pop()
        stack.append(h)
        paths.append([x.title for x in stack])
    return paths


def section_spans(text: str, headings: Sequence[Heading]) -> list[tuple[Span, int]]:
    """Section spans ``((start, end), heading_index)`` covering the whole text.

    ``heading_index`` is -1 for the text before the first heading. A section starts at its heading
    line and runs to the next heading.
    """
    out: list[tuple[Span, int]] = []
    if not headings:
        return [((0, len(text)), -1)] if text else []
    if headings[0].start > 0:
        out.append(((0, headings[0].start), -1))
    for i, h in enumerate(headings):
        nxt = headings[i + 1].start if i + 1 < len(headings) else len(text)
        out.append(((h.start, nxt), i))
    return out
