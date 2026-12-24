"""Code-aware chunking (F-CHK-08).

- Fenced code blocks (backtick or tilde) are chunks with ``type: "code"`` (and ``language`` from the
  info string). A block longer than ``chunk_size`` is split at top-level Python / JavaScript
  ``def`` / ``class`` / ``function`` boundaries (decorators, over one line or several, stay with
  their definition), packed up to the size; a unit that is still too long is split by lines.
- Prose between blocks is split on blank lines, one ``type: "prose"`` chunk per paragraph (a longer
  paragraph is sub-split with the recursive chunker).
- Text with no fences but with top-level definitions (a source file) is one code region. When the
  document's type is known it decides: a ``code`` file is not scanned for fences (one in it is part
  of a string or comment), and a document (Markdown, text, PDF, DOCX, HTML) is not a source file
  because one of its lines reads like a definition.
- An unclosed fence runs to the end of the text and counts as code.
"""

import re
from typing import Any

from retrivex.chunking.base import Chunk, ChunkConfig, ChunkingContext, build_chunks
from retrivex.chunking.headings import CODE_FILE_TYPE, FencedBlock, find_fenced_blocks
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
# A line that cannot be inside a decorator's brackets: it ends an unclosed one.
_NOT_IN_DECORATOR = (*_PY, _JS_FUNCTION, _JS_CLASS)
# File types that are documents, never source files.
_DOCUMENT_FILE_TYPES = frozenset({"md", "txt", "pdf", "docx", "html"})
_LINE = re.compile(r"[^\n]*(?:\n|$)")
_LANG_ALIASES = {"py": "python", "js": "javascript", "ts": "typescript", "jsx": "javascript"}


def _open_after(line: str, depth: int, quote: str) -> tuple[int, str]:
    """(bracket depth, open string quote) after ``line`` of a decorator, given both before it.

    One pass over the characters. Comments are skipped (``//`` only where Python's floor division
    cannot stand, at the start of the line or after a comma or an opening bracket).
    """
    i = 0
    last = ""  # the last non-blank character of code on this line
    while i < len(line):
        char = line[i]
        if quote:
            if char == "\\":
                i += 2
                continue
            if line.startswith(quote, i):
                i += len(quote)
                quote = ""
                continue
        elif char == "#" or (
            char == "/" and last in ("", ",", "(", "[", "{") and line.startswith("//", i)
        ):
            break
        elif char in "\"'`":
            quote = char * 3 if line.startswith(char * 3, i) else char
            i += len(quote)
            last = char
            continue
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(depth - 1, 0)
        if not quote and not char.isspace():
            last = char
        i += 1
    # Only a triple quote or a backtick string goes on to the next line.
    return depth, quote if quote in ('"""', "'''", "`") else ""


def _boundaries(text: str, lo: int, hi: int) -> tuple[list[int], str | None]:
    """Start offsets of top-level definitions in ``text[lo:hi]`` and the language they suggest."""
    starts: list[int] = []
    language: str | None = None
    prev_decorator = False
    pending: int | None = None
    depth, quote = 0, ""  # what a decorator has left open
    pos = lo
    while pos < hi:
        m = _LINE.match(text, pos, hi)
        if m is None or m.end() == pos:
            break
        line = text[pos : m.end()].rstrip("\n")
        is_def = False
        if depth or quote:
            if not any(p.match(line) for p in _NOT_IN_DECORATOR):
                depth, quote = _open_after(line, depth, quote)
                pos = m.end()
                continue
            depth, quote, prev_decorator, pending = 0, "", False, None  # never closed
        if _DECORATOR.match(line):
            if not prev_decorator:
                pending = pos
            prev_decorator = True
            depth, quote = _open_after(line, 0, "")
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
    file_type = context.metadata.get("file_type") if context is not None else None
    blocks: list[FencedBlock] = [] if file_type == CODE_FILE_TYPE else find_fenced_blocks(text)
    pieces: list[tuple[Span, dict[str, Any]]] = []
    if not blocks:
        source = file_type not in _DOCUMENT_FILE_TYPES and _boundaries(text, 0, len(text))[0]
        if source:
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
