"""Margin-based confidence (F-REC-06).

Each rule reports how far its signal passed its threshold (the *margin*, 0 at the threshold and 1
at double the threshold or more). The margin maps to a confidence in [0.6, 0.95], the same scale as
``analysis.decision`` uses for the chunking rules. Rules that follow from a stated requirement or
that have no threshold use the fixed values below. The scale is published in every response.

The spec's research-backing and maturity tables were never captured, so they are not used: a
confidence here depends on the input signals only. The per-technique ``strength`` (0.6 .. 0.9) is a
separate number: the author-assigned prior for how useful the technique is when its rule fires.

**Measured prior** (P22). `retrivex bench calibrate` measures the rule engine's recommendation for
each group of the sample corpus. `measured_prior` returns that rank and regret only for a request
with the same content signals, document type and chosen techniques as a calibrated group. It is
reported beside the confidence and never changes it: the measurement comes from the same small
sample corpus it is judged on, so it is not independent validation.
"""

import hashlib
import json
import logging
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from retrivex.analysis.decision import margin_confidence

logger = logging.getLogger(__name__)

CALIBRATION_RELATIVE = Path("calibration") / "results.json"
FINGERPRINT_DECIMALS = 6  # enough to tell documents apart, stable against float summation order
MEASURED_NOTE = (
    "Measured on the '{group}' group of Retrivex's own sample corpus (offline hash embedder, fake "
    "LLM, agent-written labels), for this content and these primary choices; augmentations were "
    "not measured. An in-sample measurement, not independent validation."
)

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


def signals_fingerprint(signals: Mapping[str, float], doc_type: str) -> str:
    """Identifies the content a recommendation was made for (no text, numbers only)."""
    rounded = {k: round(float(v), FINGERPRINT_DECIMALS) for k, v in signals.items()}
    payload = json.dumps({"doc_type": doc_type, "signals": rounded}, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def primary_config(
    chunking: Mapping[str, Any],
    retrieval: Mapping[str, Any],
    reranking: Mapping[str, Any],
    embedding_model: str,
) -> dict[str, Any]:
    """The comparable form of the four primary choices (augmentations are not part of it)."""
    return {
        "chunking": dict(chunking),
        "retrieval": dict(retrieval),
        "reranking": dict(reranking),
        "embedding": embedding_model,
    }


def calibration_path(bench_results_dir: str | None) -> Path:
    """`<bench results>/calibration/results.json`. `bench_results_dir` is the configured
    directory of the *default* sweep, so the calibration directory is its sibling."""
    if bench_results_dir:
        return Path(bench_results_dir).parent / CALIBRATION_RELATIVE
    return Path(__file__).resolve().parents[4] / "bench" / "results" / CALIBRATION_RELATIVE


def measured_prior(
    path: Path, *, signals: Mapping[str, float], doc_type: str, config: Mapping[str, Any]
) -> dict[str, Any] | None:
    """The calibration result for this content and these techniques, or None (no file, no match,
    or an unreadable file, which is logged)."""
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        fingerprint = signals_fingerprint(signals, doc_type)
        for group in document["groups"]:
            if group["signals_fingerprint"] != fingerprint:
                continue
            if group["recommendation"]["primaries"] != config:
                continue
            result = group["recommended_result"]
            if result is None:  # the recommended configuration itself failed to run
                return None
            return {
                "rank": int(result["rank"]),
                "regret": float(result["regret"]),
                "cells": int(result["cells"]),
                "tied_cells": int(result["tied_with_recommended"]),
                "metric": str(document["metric"]),
                "group": str(group["group"]),
                "measured_config": str(group["recommended_cell"]["label"]),
                "note": MEASURED_NOTE.format(group=group["group"]),
            }
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("calibration file unreadable", extra={"error_type": type(exc).__name__})
    return None
