"""The 20 content signals (F-ANL-02) and the line rules shared with the profiler (F-SUG-01).

Pure logic: no FastAPI or database imports. Differences from the legacy analyser (spec gaps):

* keywords and phrases match whole words only (``\\b`` anchors);
* a line is code only when a keyword appears at the start of a statement with its syntax, or the
  line is dense in code characters, or sits in a fenced block; prose with parentheses is not code;
* a formula needs LaTeX markers or an equation with variables / an equals sign, so dates and
  ranges such as ``2019-2020`` do not count;
* sentences come from ``chunking.text_utils.sentence_spans`` (no split on decimals or abbrevs);
* one heading rule serves the signals and the profiler.

Ratios are matching lines divided by ``total_lines`` (all lines, blank ones included). The sentence
and paragraph averages are taken over prose only (heading, code and table lines are blanked first),
so a heading is not a one-word "sentence" and a code file does not look like short prose.
"""

import re
from collections.abc import Iterable, Mapping, Sequence

from retrivex.chunking.text_utils import paragraph_spans, sentence_spans

SIGNAL_KEYS: tuple[str, ...] = (
    "heading_density",
    "code_ratio",
    "table_ratio",
    "list_ratio",
    "formula_ratio",
    "cross_ref_ratio",
    "question_density",
    "dialogue_ratio",
    "forward_references",
    "back_references",
    "comparison_patterns",
    "causal_chains",
    "heading_depth",
    "avg_sentence_length",
    "avg_paragraph_sentences",
    "named_entity_density",
    "vocabulary_diversity",
    "total_words",
    "total_lines",
    "total_paragraphs",
)

# Ratio signals weighted by `total_lines` when signals are merged across files.
LINE_RATIO_KEYS: tuple[str, ...] = (
    "heading_density",
    "code_ratio",
    "table_ratio",
    "list_ratio",
    "formula_ratio",
    "cross_ref_ratio",
    "question_density",
    "dialogue_ratio",
    "forward_references",
    "back_references",
    "comparison_patterns",
    "causal_chains",
)

CODE_THRESHOLD_FLAG = 0.05  # `structure.has_code_blocks` (spec A.3)

WORD_RE = re.compile(r"[^\W_]+(?:['\u2019.\-][^\W_]+)*")

# -- headings (one rule) --------------------------------------------------------------------------

_MD_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+\S")
_CAPS_HEADING = re.compile(r"^[A-Z0-9][A-Z0-9 .:\-]{1,78}[A-Z0-9.:]$")


def markdown_heading_level(line: str) -> int:
    """1-6 for ``# Title`` style lines (the ``#`` run must be followed by whitespace), else 0."""
    m = _MD_HEADING.match(line)
    return len(m.group(1)) if m else 0


def is_caps_heading(line: str) -> bool:
    """All-caps line of 3-80 characters (A-Z, digits, spaces, ``. : -``) with 2+ letters."""
    stripped = line.strip()
    if not 3 <= len(stripped) <= 80 or not _CAPS_HEADING.match(stripped):
        return False
    return sum(c.isalpha() for c in stripped) >= 2


def is_heading_line(line: str) -> bool:
    return markdown_heading_level(line) > 0 or is_caps_heading(line)


# -- tables, lists --------------------------------------------------------------------------------

_TABLE_EDGES = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_CELLS = re.compile(r"(?<=\S)\s+\|\s+(?=\S)")


def is_table_row(line: str) -> bool:
    """A pipe-delimited row: bordered by pipes, or two or more ``|`` separators between cells.

    ``a || b`` (logical or) has pipes but is not a row.
    """
    if line.count("|") < 2:
        return False
    if _TABLE_EDGES.match(line) and "||" not in line.replace("| |", ""):
        return True
    return len(_TABLE_CELLS.findall(line)) >= 2


_LIST_ITEM = re.compile(r"^\s*(?:[-*+\u2022]|\d{1,3}[.)])\s+\S")


def is_list_item(line: str) -> bool:
    return bool(_LIST_ITEM.match(line))


# -- code -----------------------------------------------------------------------------------------

_FENCE = re.compile(r"^\s*(```|~~~)")
_TRIPLE = re.compile(r'"""|\'\'\'')
# Every pattern here runs on text of any length (an uploaded document may be one long line), so it
# must be linear: two adjacent runs never match the same characters.
_CODE_LINE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p)
    for p in (
        r"^\s*(?:async\s+)?(?:def|class)\s+\w[^\n]*[:({]\s*$",  # def f(x): / class A:
        r"^\s*(?:export\s+)?(?:async\s+)?function\s*+(?:\*\s*+)?(?:\w++\s*+)?\([^)]*\)[^\n]*\{?\s*$",
        r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?(?:class|interface|enum)\s+\w[^\n]*\{\s*$",
        r"^\s*import\s+[\w.]+(?:\s+as\s+\w+)?(?:\s*,\s*[\w.]+)*\s*+(?:;\s*+)?$",  # import os
        r"^\s*from\s+[\w.]+\s+import\s+\S",  # from a import b
        r"^\s*import\s++[^\n]*\bfrom\s+['\"]",  # import x from 'y'
        r"^\s*import\s+['\"]",
        r"^\s*(?:export\s+)?(?:const|let|var)\s+\w[^\n=]*=",  # const x = ...
        r"^\s*return(?:\s*+(?:;\s*+)?$|\s*[(\[{]|\s++[^\n]*[;)\]}]\s*$)",
        r"^\s*(?:if|elif|while|for|with|except|switch|catch)\b[^\n]*[:{]\s*$",
        r"^\s*(?:if|while|for|switch|catch)\s*\([^\n]*\)\s*+(?:\{\s*+)?$",
        # `else if ...:`: the condition ends on a non-space, so a run of blanks is scanned once.
        r"^\s*(?:\}\s*)?(?:else\s++if\b[^\n]*(?<!\s)|else|try|finally)\s*+[:{]\s*$",
        r"^\s*\}\s*(?:else|catch|finally)\b[^\n]*\{\s*$",
        r"^\s*(?:raise|yield|await|assert|throw)\s+\S[^\n]*[;)\]}]\s*$",
        r"^\s*@[\w.]+(?:\([^\n]*\))?\s*$",  # decorator
        r"^#!",  # shebang
        r"(?:\)|\b\w+)\s*=>\s*[\w({\[]",  # arrow function
        r"^\s*[}\])]+[;,]?\s*$",  # closing bracket line
        r"^\s*(?://|/\*|\*/|<!--)",  # comment markers
        r"^\s*[\w.\[\]'\"]+\s*(?:[-+*/|&]?=)\s*[^\s=][^\n]*[;)\]}]\s*$",  # assignment
    )
)
_CODE_CHARS = frozenset("{}[]();=<>")


def code_line_mask(lines: Sequence[str]) -> list[bool]:
    """Per line: is it code. Fenced blocks and docstring delimiters count; prose does not."""
    mask: list[bool] = []
    in_fence = False
    for line in lines:
        if _FENCE.match(line):
            in_fence = not in_fence
            mask.append(True)
            continue
        if in_fence:
            mask.append(True)
            continue
        stripped = line.strip()
        if not stripped:
            mask.append(False)
            continue
        if _TRIPLE.search(stripped) and (
            stripped.startswith(('"""', "'''", 'r"""', "r'''")) or stripped.endswith(('"""', "'''"))
        ):
            mask.append(True)
            continue
        if any(p.search(line) for p in _CODE_LINE_PATTERNS):
            mask.append(True)
            continue
        hits = sum(1 for c in stripped if c in _CODE_CHARS)
        mask.append(hits >= 3 and hits / len(stripped) >= 0.12)
    return mask


# -- formulas, phrases ----------------------------------------------------------------------------

_LATEX = re.compile(
    r"\$\$|(?<!\\)\$[^$\n]+(?<!\\)\$|\\\[|\\\(|\\(?:frac|int|sum|prod|sqrt|alpha|beta|gamma|delta|"
    r"theta|lambda|mu|sigma|pi|infty|partial|nabla|cdot|times|leq|geq|neq|approx)\b|"
    r"\\begin\{(?:equation|align|gather|math)\*?\}"
)
_NUM_EQUATION = re.compile(
    r"\d(?:\.\d+)?\s*[+\-*/\u00d7\u00f7^]\s*\d(?:\.\d+)?\s*=\s*[-+]?\d"
)  # 2 + 2 = 4 (needs the equals sign, so a date or range is not a formula)
_VAR_EQUATION = re.compile(
    r"(?<![\w.])[A-Za-z]\w{0,2}(?:\([A-Za-z0-9, ]{1,12}\))?\s*=\s*[-+(]?[\w.]+(?:\^\w+)?"
    r"(?:\s*[+\-*/^]\s*[-+(]?[\w.]+(?:\^\w+)?)+"
)  # E = mc^2, y = 2x + 1, f(x) = x^2 - 1


def is_formula_line(line: str, *, is_code: bool = False) -> bool:
    if _LATEX.search(line):
        return True
    if is_code:
        return False
    return bool(_NUM_EQUATION.search(line) or _VAR_EQUATION.search(line))


def _phrases(*items: str) -> re.Pattern[str]:
    parts = [re.escape(i).replace(r"\ ", r"\s+") for i in items]
    return re.compile(r"(?<![\w])(?:" + "|".join(parts) + r")(?![\w])", re.IGNORECASE)


CROSS_REF_PHRASES: tuple[str, ...] = (
    "see section", "see sections", "see chapter", "see appendix", "see figure", "see table",
    "see also", "refer to", "refers to", "referred to in", "as described in", "as defined in",
    "as mentioned in", "as noted in", "as discussed in", "described in section",
    "pursuant to", "under section", "subject to section", "in accordance with section",
    "cf.", "ibid", "ibid.", "op. cit.", "supra", "infra",
)  # fmt: skip
FORWARD_PHRASES: tuple[str, ...] = (
    "see below", "as we will see", "as will be shown", "later in", "later on",
    "in the next section",
    "in the following section", "will be discussed", "will be described", "described below",
    "discussed below", "the following chapter", "in subsequent",
)  # fmt: skip
BACK_PHRASES: tuple[str, ...] = (
    "as mentioned above", "as discussed above", "described above", "see above", "as stated above",
    "as noted earlier", "mentioned earlier", "discussed earlier", "previously", "aforementioned",
    "as we saw", "in the previous section", "in the preceding",
)  # fmt: skip
COMPARISON_PHRASES: tuple[str, ...] = (
    "vs", "vs.", "versus", "compared to", "compared with", "unlike", "whereas",
    "difference between", "in contrast",
)  # fmt: skip
CAUSAL_PHRASES: tuple[str, ...] = (
    "because", "therefore", "due to", "thus", "hence", "as a result", "consequently",
)  # fmt: skip

_CROSS_REF = _phrases(*CROSS_REF_PHRASES)
_FORWARD = _phrases(*FORWARD_PHRASES)
_BACK = _phrases(*BACK_PHRASES)
_COMPARISON = _phrases(*COMPARISON_PHRASES)
_CAUSAL = _phrases(*CAUSAL_PHRASES)
# A line opening with a quote, or a quotation followed by a speech verb. An opening \u201c does not
# close the quotation before it, so only the first one after a closing quote is tried (a later one
# can match nothing more); trying each would rescan the rest of the line every time.
_DIALOGUE = re.compile(
    r"^\s*[\"\u201c\u2018][^\n]{2,}|"
    r"(?:\"|(?<![^\"\u201d\n])[^\"\u201c\u201d\n]*+\u201c)[^\"\u201d\n]{2,}[,.!?][\"\u201d]\s+"
    r"(?:\w+\s+){0,2}(?:said|asked|replied|answered|whispered|shouted|cried)\b"
)
_NAMED_ENTITY = re.compile(
    r"(?<=[a-z,;:)] )((?:[A-Z][a-z]+ )+[A-Z][a-z]+)\b"
)  # two or more capitalised words after a lowercase letter or , ; : )


# -- computation ----------------------------------------------------------------------------------


def words_of(text: str) -> list[str]:
    return WORD_RE.findall(text)


def _round(value: float, places: int) -> float:
    return round(value, places)


def compute_signals(text: str) -> dict[str, float | int]:
    """The 20 signals for ``text`` (keys in ``SIGNAL_KEYS`` order)."""
    lines = text.splitlines()
    total_lines = max(len(lines), 1)
    words = words_of(text)
    total_words = len(words)
    total_paragraphs = max(len(paragraph_spans(text)), 1)

    code_mask = code_line_mask(lines)
    code_ratio = sum(code_mask) / total_lines if lines else 0.0
    # In a code-dominated file `# comment` lines are comments, not headings.
    headings_allowed = code_ratio < 0.3
    in_fence = False
    prose_lines: list[str] = []  # headings, code and table rows blanked: sentence statistics
    counts = dict.fromkeys(LINE_RATIO_KEYS, 0)
    heading_depth = 0
    caps_seen = False
    for line, is_code in zip(lines, code_mask, strict=True):
        if _FENCE.match(line):
            in_fence = not in_fence
        stripped = line.strip()
        if not stripped:
            prose_lines.append("")
            continue
        is_heading = False
        if headings_allowed and not in_fence:
            level = markdown_heading_level(line)
            if level:
                is_heading = True
                counts["heading_density"] += 1
                heading_depth = max(heading_depth, level)
            elif not is_code and is_caps_heading(line):
                is_heading = True
                counts["heading_density"] += 1
                caps_seen = True
        is_table = is_table_row(line)
        prose_lines.append("" if is_heading or is_code or is_table else line)
        if is_code:
            counts["code_ratio"] += 1
        if is_table:
            counts["table_ratio"] += 1
        if is_list_item(line):
            counts["list_ratio"] += 1
        if is_formula_line(line, is_code=is_code):
            counts["formula_ratio"] += 1
        if not is_code:
            if _CROSS_REF.search(line):
                counts["cross_ref_ratio"] += 1
            if stripped.endswith("?"):
                counts["question_density"] += 1
            if _DIALOGUE.search(line):
                counts["dialogue_ratio"] += 1
            if _FORWARD.search(line):
                counts["forward_references"] += 1
            if _BACK.search(line):
                counts["back_references"] += 1
            if _COMPARISON.search(line):
                counts["comparison_patterns"] += 1
            if _CAUSAL.search(line):
                counts["causal_chains"] += 1
    if heading_depth == 0 and caps_seen:
        heading_depth = 1

    signals: dict[str, float | int] = {
        k: _round(counts[k] / total_lines, 4) for k in LINE_RATIO_KEYS
    }
    signals["heading_depth"] = min(heading_depth, 6)
    prose = "\n".join(prose_lines)
    prose_words = len(words_of(prose))
    sentences = len(sentence_spans(prose)) if prose_words else 0
    prose_paragraphs = len(paragraph_spans(prose))
    signals["avg_sentence_length"] = _round(prose_words / sentences, 1) if sentences else 0.0
    signals["avg_paragraph_sentences"] = (
        _round(sentences / prose_paragraphs, 1) if prose_paragraphs else 0.0
    )
    entities = len(_NAMED_ENTITY.findall(text))
    signals["named_entity_density"] = _round(entities / total_words, 4) if total_words else 0.0
    signals["vocabulary_diversity"] = (
        _round(len({w.lower() for w in words}) / total_words, 4) if total_words else 0.0
    )
    signals["total_words"] = total_words
    signals["total_lines"] = total_lines
    signals["total_paragraphs"] = total_paragraphs
    return {k: signals[k] for k in SIGNAL_KEYS}


def merge_signals(parts: Iterable[Mapping[str, float]]) -> dict[str, float | int]:
    """Combine per-file signals into one corpus fingerprint, deterministically.

    Line ratios are weighted by ``total_lines``; ``avg_sentence_length``, ``named_entity_density``
    and ``vocabulary_diversity`` by ``total_words``; ``avg_paragraph_sentences`` by
    ``total_paragraphs``; ``heading_depth`` is the maximum; the totals are summed. The result
    depends only on the values and their order. No parts gives the empty-text signals.
    """
    items = [p for p in parts if p]
    if not items:
        return compute_signals("")
    lines = [float(p.get("total_lines", 1)) for p in items]
    words = [float(p.get("total_words", 0)) for p in items]
    paras = [float(p.get("total_paragraphs", 1)) for p in items]

    def weighted(key: str, weights: list[float], places: int) -> float:
        total = sum(weights)
        if total <= 0:
            return 0.0
        return _round(
            sum(float(p.get(key, 0)) * w for p, w in zip(items, weights, strict=True)) / total,
            places,
        )

    merged: dict[str, float | int] = {k: weighted(k, lines, 4) for k in LINE_RATIO_KEYS}
    merged["heading_depth"] = int(max(float(p.get("heading_depth", 0)) for p in items))
    merged["avg_sentence_length"] = weighted("avg_sentence_length", words, 1)
    merged["avg_paragraph_sentences"] = weighted("avg_paragraph_sentences", paras, 1)
    merged["named_entity_density"] = weighted("named_entity_density", words, 4)
    merged["vocabulary_diversity"] = weighted("vocabulary_diversity", words, 4)
    merged["total_words"] = int(sum(words))
    merged["total_lines"] = int(sum(lines))
    merged["total_paragraphs"] = int(sum(paras))
    return {k: merged[k] for k in SIGNAL_KEYS}
