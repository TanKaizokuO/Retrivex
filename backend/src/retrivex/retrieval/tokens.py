"""Words of a text in any script, for BM25 (the memory backend and the reranker).

Plain ASCII text gives the `[a-z0-9]+` runs, lower-cased. Other text is NFKC-normalised and
case-folded, and a word is a run of letters, digits and combining marks, so accents and vowel signs
stay inside it. Chinese, Japanese and Korean are written without spaces between words, so a run of
those characters becomes its overlapping pairs.

The offline hash embedder has its own, ASCII-only tokenizer (see `providers/embeddings/hash.py`).
"""

from __future__ import annotations

import re
import unicodedata

# Words the memory backend's keyword search ignores (a subset of Postgres's english list).
STOPWORDS = frozenset(
    {
        *("a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "if", "in", "into"),
        *("is", "it", "no", "not", "of", "on", "or", "such", "that", "the", "their", "then"),
        *("there", "these", "they", "this", "to", "was", "will", "with"),
    }
)

_ASCII_WORD_RE = re.compile(r"[a-z0-9]+")
# Kana, CJK ideographs (with the extensions and compatibility forms) and Hangul syllables.
_CJK = (
    "\u3005\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff\U00020000-\U0003ffff"
)
_RUN_RE = re.compile(rf"([{_CJK}]+)|[^\s{_CJK}]+")


def words(text: str) -> list[str]:
    """The lower-cased words of `text`, in order (stop words included, nothing stemmed)."""
    if text.isascii():
        return _ASCII_WORD_RE.findall(text.lower())
    folded = unicodedata.normalize("NFKC", text).casefold()
    kept = "".join(c if unicodedata.category(c)[0] in "LMN" else " " for c in folded)
    out: list[str] = []
    for match in _RUN_RE.finditer(kept):
        run = match.group()
        if match.group(1) is None or len(run) == 1:
            out.append(run)
        else:
            out.extend(run[i : i + 2] for i in range(len(run) - 1))
    return out


def has_search_terms(query: str) -> bool:
    """Whether any word of the query is left for a keyword search to look for."""
    return any(word not in STOPWORDS for word in words(query))
