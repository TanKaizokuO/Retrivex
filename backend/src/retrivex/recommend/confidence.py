"""Margin-based confidence (F-REC-06).

Each rule reports how far its signal passed its threshold (the *margin*, 0 at the threshold and 1
at double the threshold or more). The margin maps to a confidence in [0.6, 0.95], the same scale as
``analysis.decision`` uses for the chunking rules. Rules that follow from a stated requirement or
that have no threshold use the fixed values below. The scale is published in every response.

The spec's research-backing and maturity tables were never captured, so they are not used: a
confidence here depends on the input signals only. The per-technique ``strength`` (0.6 .. 0.9) is a
separate number: the author-assigned prior for how useful the technique is when its rule fires.
"""

from collections.abc import Iterable

from retrivex.analysis.decision import margin_confidence

CONFIDENCE_REQUIREMENT = 0.8  # the rule follows from a requirement the caller stated
CONFIDENCE_DEFAULT = 0.5  # no rule matched; the default branch
CONFIDENCE_FALLBACK_CAP = 0.5  # the preferred technique cannot run, a substitute was chosen
CONFIDENCE_INSUFFICIENT = 0.3  # not enough text to measure

SCALE: tuple[dict[str, object], ...] = (
    {"value": 0.95, "meaning": "The signal is at least double its threshold (margin 1)."},
    {"value": 0.8, "meaning": "The rule follows from a requirement you stated (budget, doc type)."},
    {"value": 0.6, "meaning": "The signal is exactly at its threshold (margin 0)."},
    {"value": 0.5, "meaning": "Default branch: no rule matched, or a substitute was chosen."},
    {"value": 0.3, "meaning": "Not enough text to measure."},
)
SCALE_NOTE = (
    "Confidence = 0.6 + 0.35 x margin, where margin = min((value - threshold) / threshold, 1) "
    "for a signal above its threshold. It measures how clearly the input matched the rule, not "
    "retrieval quality; it is not calibrated against any benchmark. Overall confidence is the "
    "unweighted mean of the chosen techniques' confidences, the embedding model included."
)


def margin(value: float, threshold: float, *, below: bool = False) -> float:
    """How far ``value`` passed ``threshold`` (0 at the threshold, 1 at double it or more).

    ``below`` flips the direction for rules of the form ``value < threshold``. A value on the wrong
    side of the threshold gives 0."""
    if threshold <= 0:
        return 1.0 if (value > threshold and not below) else 0.0
    excess = (threshold - value) / threshold if below else (value - threshold) / threshold
    return min(max(excess, 0.0), 1.0)


def from_margin(m: float) -> float:
    """The confidence for a margin in [0, 1]."""
    return margin_confidence(1.0 + min(max(m, 0.0), 1.0), 1.0)


def signal_confidence(value: float, threshold: float, *, below: bool = False) -> float:
    return from_margin(margin(value, threshold, below=below))


def overall(confidences: Iterable[float]) -> float:
    """The unweighted mean, rounded to 2 places (0.0 for no techniques)."""
    values = list(confidences)
    return round(sum(values) / len(values), 2) if values else 0.0


def scale() -> dict[str, object]:
    return {"points": [dict(p) for p in SCALE], "formula": SCALE_NOTE}
