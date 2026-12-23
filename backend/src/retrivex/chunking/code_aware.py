"""Code-aware chunking (F-CHK-08).

- Fenced code blocks (backtick or tilde) are chunks with ``type: "code"`` (and ``language`` from the
  info string). A block longer than ``chunk_size`` is split at top-level Python / JavaScript
  ``def`` / ``class`` / ``function`` boundaries (decorators stay with their definition), packed up
  to the size; a unit that is still too long is split by lines.
- Prose between blocks is split on blank lines, one ``type: "prose"`` chunk per paragraph (a longer
  paragraph is sub-split with the recursive chunker).
- Text with no fences but with top-level definitions (a source file) is one code region.
- An unclosed fence runs to the end of the text and counts as code.
"""

import re
from typing import Any

from retrivex.chunking.base import Chunk, ChunkConfig, ChunkingContext, build_chunks
from retrivex.chunking.headings import FencedBlock, find_fenced_blocks
from retrivex.chunking.recursive import chunk_region, split_region
from retrivex.chunking.text_utils import Span, paragraph_spans, trim_lines

# No two `[ \t]*` (or `\w+` and `[^\n]*`) may touch: a failing line would be retried at every split
# between them, which is quadratic on a long run.
_PY_DEF = re.compile(r"^(?:async[ \t]+)?def[ \t]+\w+[ \t]*\(")
_PY_CLASS = re.compile(r"^class[ \t]+\w+[ \t]*(?:\([^\n]*\)[ \t]*)?:")
_JS_FUNCTION = re.compile(
    r"^(?:export[ \t]+)?(?:default[ \t]+)?(?:async[ \t]+)?function\b\*?[ \t]*(?:\w+[ \t]*)?\("
)
_JS_CLASS = re.compile(
    r"^(?:export[ \t]+)?(?:default[ \t]+)?(?:abstract[ \t]+)?class[ \t]+\w[^\n]*\{"
)
_JS_ARROW = re.compile(
    r"^(?:export[ \t]+)?(?:const|let|var)[ \t]+\w+[ \t]*=[ \t]*(?:async[ \t]*)?"
    r"(?:\([^\n]*\)|\w+)[ \t]*=>"
)
_DECORATOR = re.compile(r"^@[\w.]+")
_PY = (_PY_DEF, _PY_CLASS)
_JS = (_JS_FUNCTION, _JS_CLASS, _JS_ARROW)
_LINE = re.compile(r"[^\n]*(?:\n|$)")
_LANG_ALIASES = {"py": "python", "js": "javascript", "ts": "typescript", "jsx": "javascript"}


def _boundaries(text: str, lo: int, hi: int) -> tuple[list[int], str | None]:
    """Start offsets of top-level definitions in ``text[lo:hi]`` and the language they suggest."""
    starts: list[int] = []
    language: str | None = None
    prev_decorator = False
    pending: int | None = None
    pos = lo
    while pos < hi:
        m = _LINE.match(text, pos, hi)
        if m is None or m.end() == pos:
            break
        line = text[pos : m.end()].rstrip("\n")
        is_def = False
        if _DECORATOR.match(line):
            if not prev_decorator:
                pending = pos
            prev_decorator = True
        else:
            if any(p.match(line) for p in _PY):
                is_def, language = True, language or "python"
            elif any(p.match(line) for p in _JS):
                is_def, language = True, language or "javascript"
            if is_def:
                starts.append(pending if prev_decorator and pending is not None else pos)
            prev_decorator = False
            pending = None
        pos = m.end()
    return starts, language


def _pack(text: str, units: list[Span], size: int) -> list[Span]:
    """Greedily join consecutive units up to ``size``; a unit longer than ``size`` is line-split."""
    out: list[Span] = []
    group: Span | None = None
    for lo, hi in units:
        if hi - lo > size:
            if group is not None:
                out.append(group)
                group = None
            out.extend(split_region(text, lo, hi, size, level=1))
        elif group is not None and hi - group[0] <= size:
            group = (group[0], hi)
        else:
            if group is not None:
                out.append(group)
            group = (lo, hi)
    if group is not None:
        out.append(group)
    return out


def _code_region(
    text: str, lo: int, hi: int, size: int, language: str | None
) -> list[tuple[Span, dict[str, Any]]]:
    starts, guessed = _boundaries(text, lo, hi)
    language = _LANG_ALIASES.get(language, language) if language else guessed
    base: dict[str, Any] = {"type": "code", "language": language}
    if hi - lo <= size:
        trimmed = trim_lines(text, lo, hi)
        return [(trimmed, base)] if trimmed else []
    cuts = sorted({lo, *starts})
    units = [(a, b) for a, b in zip(cuts, [*cuts[1:], hi], strict=True)]
    pieces = [t for s in _pack(text, units, size) if (t := trim_lines(text, *s)) is not None]
    return [(piece, {**base, "part": i, "parts": len(pieces)}) for i, piece in enumerate(pieces, 1)]


def _prose_region(
    text: str, lo: int, hi: int, config: ChunkConfig
) -> list[tuple[Span, dict[str, Any]]]:
    out: list[tuple[Span, dict[str, Any]]] = []
    for s, e in paragraph_spans(text[lo:hi]):
        a, b = lo + s, lo + e
        if b - a <= config.chunk_size:
            out.append(((a, b), {"type": "prose"}))
            continue
        parts = chunk_region(text, a, b, config.chunk_size, config.overlap)
        out.extend(
            (p, {"type": "prose", "part": i, "parts": len(parts)}) for i, p in enumerate(parts, 1)
        )
    return out


def chunk_code_aware(
    text: str, config: ChunkConfig, context: ChunkingContext | None = None
) -> list[Chunk]:
    size = config.chunk_size
    blocks: list[FencedBlock] = find_fenced_blocks(text)
    pieces: list[tuple[Span, dict[str, Any]]] = []
    if not blocks:
        starts, _ = _boundaries(text, 0, len(text))
        if starts:
            pieces = _code_region(text, 0, len(text), size, None)
        else:
            pieces = _prose_region(text, 0, len(text), config)
    else:
        pos = 0
        for block in blocks:
            pieces.extend(_prose_region(text, pos, block.start, config))
            pieces.extend(_code_region(text, block.start, block.end, size, block.language))
            pos = block.end
        pieces.extend(_prose_region(text, pos, len(text), config))
    return build_chunks(text, [p for p, _ in pieces], [m for _, m in pieces])
