"""Document-type classification (F-ANL-03, F-SUG-02): one shared type list and one classifier.

Tier 1 is the whole-word keyword tier over the first 2000 characters (resume, legal, financial,
support; first match wins). Tier 2 is the optional zero-shot NLI model (``RETRIVEX_ENABLE_NLI`` and
the ``local`` extra; D23). Tier 3 is a signal and keyword scorer so every produced type has a rule.
Every result says where it came from (``source``) and which rule fired.

Pure logic: no FastAPI or database imports.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from retrivex.analysis.signals import compute_signals

DOC_TYPES: tuple[str, ...] = (
    "general",
    "legal",
    "financial",
    "support",
    "medical",
    "technical",
    "academic",
    "code",
)
KEYWORD_SAMPLE_CHARS = 2000
NLI_LABELS: tuple[str, ...] = (
    "legal",
    "medical",
    "technical",
    "support",
    "academic",
    "financial",
    "general",
)
NLI_MODELS: tuple[str, ...] = (
    "valhalla/distilbart-mnli-12-1",
    "typeform/distilbert-base-uncased-mnli",
)
NLI_SAMPLE_CHARS = 1500
FALLBACK_CONFIDENCE = 0.5

RESUME_KEYWORDS = (
    "experience", "education", "skills", "projects", "certifications", "resume", "cv",
    "curriculum vitae",
)  # fmt: skip
LEGAL_KEYWORDS = (
    "hereby", "agreement", "notary", "jurisdiction", "confidentiality", "indemnification",
    "severability",
)  # fmt: skip
FINANCIAL_KEYWORDS = (
    "balance sheet", "cash flow", "revenue", "fiscal year", "audit", "ebitda",
)  # fmt: skip
SUPPORT_KEYWORDS = (
    "frequently asked questions", "how do i", "contact us", "support guide", "troubleshooting",
)  # fmt: skip
MEDICAL_KEYWORDS = (
    "patient", "patients", "diagnosis", "treatment", "symptom", "symptoms", "clinical", "dosage",
    "medication", "therapy", "hospital", "physician",
)  # fmt: skip
ACADEMIC_KEYWORDS = (
    "abstract", "methodology", "hypothesis", "literature review", "et al", "doi", "citation",
    "citations", "peer-reviewed", "theorem", "empirical",
)  # fmt: skip
TECHNICAL_KEYWORDS = (
    "api", "endpoint", "endpoints", "configuration", "install", "installation", "server",
    "database", "deployment", "parameter", "parameters", "latency", "authentication", "sdk",
    "schema", "request", "response",
)  # fmt: skip

# (type, keywords, minimum distinct hits, confidence), evaluated in this order.
KEYWORD_RULES: tuple[tuple[str, tuple[str, ...], int, float, str], ...] = (
    ("general", RESUME_KEYWORDS, 4, 0.95, "resume"),  # a resume is not its own type
    ("legal", LEGAL_KEYWORDS, 3, 0.90, "legal_keywords"),
    ("financial", FINANCIAL_KEYWORDS, 2, 0.85, "financial_keywords"),
    ("support", SUPPORT_KEYWORDS, 2, 0.85, "support_keywords"),
)

# Searched over a whole uploaded document, so every pattern must run in linear time: two adjacent
# runs never match the same characters, and indentation is ``^[^\S\n]*+`` (``^\s*`` would rescan all
# following blank lines from every line start).
_CODE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.MULTILINE)
    for p in (
        r"^[^\S\n]*+(?:async\s++)?def\s++\w++\s*+\(",
        r"^[^\S\n]*+(?:export\s++)?(?:async\s++)?function\s*+(?:\*\s*+)?(?:\w++\s*+)?\(",
        r"^[^\S\n]*+(?:export\s++)?(?:const|let|var)\s++\w[^\n=]*+=",
        r"^[^\S\n]*+(?:class|interface)\s++\w[^\n]*[:({][^\S\n]*+$",
        r"^[^\S\n]*+(?:from\s++[\w.]++\s++import\s++\S"
        r"|import\s++[\w.]++(?:\s++as\s++\w++)?[^\S\n]*+(?:;[^\S\n]*+)?$"
        r"|import\s++[^\n]*\bfrom\s++['\"])",
        r"\)\s*+=>\s*+[{(\w]|^[^\S\n]*+#include\s*+[<\"]"
        r"|^[^\S\n]*+(?:public|private|protected)\s++(?:static\s++)?\w",
    )
)
CODE_PATTERN_MIN_HITS = 3  # of 6 (the legacy rule accepted 2)
CODE_RATIO_MIN = 0.3


@dataclass(frozen=True)
class Classification:
    doc_type: str
    confidence: float
    source: str  # keyword | nli | signals | default
    rule: str
    matched: tuple[str, ...] = ()
    nli_error: str | None = field(default=None)

    def as_dict(self) -> dict[str, Any]:
        return {
            "doc_type": self.doc_type,
            "confidence": self.confidence,
            "source": self.source,
            "rule": self.rule,
            "matched": list(self.matched),
            "nli_error": self.nli_error,
        }


class NliUnavailable(Exception):
    """The zero-shot model cannot run (extra not installed, weights missing, inference failed)."""


@lru_cache(maxsize=256)
def _keyword_regex(keyword: str) -> re.Pattern[str]:
    body = re.escape(keyword).replace(r"\ ", r"\s+").replace(r"\-", "-")
    return re.compile(rf"(?<![\w]){body}(?![\w])")


def keyword_hits(text_lower: str, keywords: Sequence[str]) -> list[str]:
    """Distinct keywords found as whole words ("cv" does not match inside "recovery")."""
    return [k for k in keywords if _keyword_regex(k).search(text_lower)]


def keyword_tier(text: str) -> Classification | None:
    """The first keyword rule that fires on the first 2000 characters, or None."""
    sample = text[:KEYWORD_SAMPLE_CHARS].lower()
    for doc_type, keywords, minimum, confidence, rule in KEYWORD_RULES:
        hits = keyword_hits(sample, keywords)
        if len(hits) >= minimum:
            return Classification(doc_type, confidence, "keyword", rule, tuple(hits))
    return None


def code_pattern_hits(text: str) -> int:
    return sum(1 for p in _CODE_PATTERNS if p.search(text))


def score_by_signals(text: str, signals: Mapping[str, float] | None = None) -> Classification:
    """Tier 3: code, medical, academic, technical by whole-word keywords and the line signals."""
    sig = signals if signals is not None else compute_signals(text)
    sample = text[:KEYWORD_SAMPLE_CHARS].lower()
    patterns = code_pattern_hits(text)
    code_ratio = float(sig.get("code_ratio", 0))
    if code_ratio >= CODE_RATIO_MIN or patterns >= CODE_PATTERN_MIN_HITS:
        confidence = 0.8 + (
            0.1 if code_ratio >= CODE_RATIO_MIN and patterns >= CODE_PATTERN_MIN_HITS else 0
        )
        return Classification("code", round(confidence, 2), "signals", "code_signals")
    for doc_type, keywords, minimum, rule in (
        ("medical", MEDICAL_KEYWORDS, 3, "medical_keywords"),
        ("academic", ACADEMIC_KEYWORDS, 3, "academic_keywords"),
        ("technical", TECHNICAL_KEYWORDS, 4, "technical_keywords"),
    ):
        hits = keyword_hits(sample, keywords)
        if len(hits) >= minimum:
            confidence = min(
                0.9 if doc_type != "technical" else 0.8, 0.7 + 0.05 * (len(hits) - minimum)
            )
            return Classification(doc_type, round(confidence, 2), "signals", rule, tuple(hits))
    return Classification("general", FALLBACK_CONFIDENCE, "default", "no_rule_matched")


@lru_cache(maxsize=2)
def _nli_pipeline(model: str) -> Any:
    from transformers import pipeline  # type: ignore[import-not-found,unused-ignore]

    return pipeline("zero-shot-classification", model=model, device=-1)


def nli_classify(text: str) -> tuple[str, float]:
    """Top label and score from the zero-shot model; ``NliUnavailable`` when it cannot run.

    Synchronous and CPU bound: callers run it in a worker thread.
    """
    last: Exception | None = None
    for model in NLI_MODELS:
        try:
            pipe = _nli_pipeline(model)
        except (ImportError, OSError, ValueError, RuntimeError) as exc:
            last = exc
            continue
        try:
            out = pipe(text[:NLI_SAMPLE_CHARS], list(NLI_LABELS))
            return str(out["labels"][0]), round(float(out["scores"][0]), 4)
        except (RuntimeError, ValueError, KeyError, IndexError) as exc:
            raise NliUnavailable(f"inference failed ({type(exc).__name__})") from exc
    reason = type(last).__name__ if last is not None else "unknown"
    raise NliUnavailable(f"the NLI model could not be loaded ({reason}); install the `local` extra")


def classify(
    text: str,
    signals: Mapping[str, float] | None = None,
    *,
    enable_nli: bool = False,
) -> Classification:
    """Classify ``text``. Never raises for a missing model: the NLI tier reports ``nli_error``."""
    if not text.strip():
        return Classification("general", FALLBACK_CONFIDENCE, "default", "empty_text")
    tier1 = keyword_tier(text)
    if tier1 is not None:
        return tier1
    nli_error: str | None = None
    if enable_nli:
        try:
            label, score = nli_classify(text)
        except NliUnavailable as exc:
            nli_error = str(exc)
        else:
            doc_type = label if label in DOC_TYPES else "general"
            return Classification(doc_type, score, "nli", "nli_zero_shot")
    scored = score_by_signals(text, signals)
    if nli_error is None:
        return scored
    return Classification(
        scored.doc_type, scored.confidence, scored.source, scored.rule, scored.matched, nli_error
    )
