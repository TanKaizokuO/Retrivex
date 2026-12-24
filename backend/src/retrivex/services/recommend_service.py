"""Recommendation orchestration (P20): the live vocabulary, worker threads and persistence.

Every endpoint ends in ``engine.recommend`` with the same arguments for the same profile.
"""

from collections.abc import Mapping
from typing import Any

import anyio
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.analysis.profile import profile_text
from retrivex.analysis.report import recommended_config
from retrivex.config import Settings
from retrivex.db.models.project import Project
from retrivex.db.models.user import utcnow
from retrivex.errors import AppError, ErrorCode
from retrivex.ingest.validation import EXTENSION_TYPES
from retrivex.providers.allowlist import allowed_llm_models, real_llm_configured
from retrivex.recommend import engine, suggest, vocabulary
from retrivex.recommend.choices import choices_from

METRIC_KEYS = (
    "total_words",
    "repetition_score",
    "has_complex_structure",
    "content_density",
    "language_complexity",
    "code_block_count",
)


def signals_and_metrics(
    profile: Mapping[str, Any],
) -> tuple[dict[str, float], dict[str, Any]]:
    """The engine's two inputs from a content profile (``total_words`` falls back to the
    signals' own count)."""
    signals = dict(profile["content_signals"])
    metrics = {key: profile.get(key) for key in METRIC_KEYS}
    if metrics["total_words"] is None:
        metrics["total_words"] = int(signals.get("total_words", 0))
    return signals, metrics


def describe_vocabulary(settings: Settings) -> dict[str, Any]:
    """The vocabulary plus what a client needs to check an upload or offer a model."""
    llm = real_llm_configured(settings)
    return {
        **vocabulary.build(settings).as_dict(),
        "limits": {
            "max_upload_mb": settings.max_upload_size_mb,
            "zip_max_total_mb": settings.zip_max_total_mb,
            "zip_max_entries": settings.zip_max_entries,
        },
        # Legacy .doc is detected only to be refused (D22).
        "file_types": {ext: kind for ext, kind in EXTENSION_TYPES.items() if kind != "doc"},
        "llm": {
            "configured": llm,
            "default_model": settings.llm_model if llm else None,
            "models": allowed_llm_models(settings) if llm else [],
        },
    }


async def recommend(
    settings: Settings,
    *,
    profile: Mapping[str, Any] | None,
    doc_type: str | None,
    **requirements: Any,
) -> dict[str, Any]:
    """``profile`` runs the signal rules; None runs the requirement rules."""
    signals, metrics = signals_and_metrics(profile) if profile is not None else (None, None)
    resolved = (doc_type or (profile or {}).get("doc_type") or "general").strip().lower()

    def run() -> dict[str, Any]:
        return engine.recommend(
            vocabulary.build(settings),
            signals=signals,
            metrics=metrics,
            doc_type=resolved,
            **requirements,
        ).as_dict()

    return await anyio.to_thread.run_sync(run)


async def suggest_recommend(
    settings: Settings,
    *,
    text: str | None,
    profile: Mapping[str, Any] | None,
    doc_type: str | None,
    **requirements: Any,
) -> dict[str, Any]:
    """Primary plus two alternatives. ``profile`` wins over ``text``; ``doc_type`` wins over the
    profile's."""

    def run() -> dict[str, Any]:
        used = dict(profile) if profile is not None else profile_text(
            text or "", doc_type, enable_nli=settings.enable_nli
        )  # fmt: skip
        signals, metrics = signals_and_metrics(used)
        resolved = doc_type or used.get("doc_type") or "general"
        used["doc_type"] = resolved
        result = suggest.suggest(
            vocabulary.build(settings),
            signals=signals,
            metrics=metrics,
            doc_type=resolved,
            **requirements,
        )
        return {**result, "profile": used}

    return await anyio.to_thread.run_sync(run)


async def recommend_project(
    session: AsyncSession,
    settings: Settings,
    project: Project,
    *,
    corpus_size: str | None,
    priority: str | None,
    budget: str | None,
    **requirements: Any,
) -> dict[str, Any]:
    """Recommend from the project's stored analysis and store the result on it."""
    stored = project.analysis_result
    if not stored or not stored.get("content_signals"):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "Analyse the project before asking for a recommendation",
            details={"reason": "not_analyzed"},
        )
    previous = stored.get("recommendation") or {}
    result = await recommend(
        settings,
        # An analysis stored without metrics only has the signals' word count for the modifiers.
        profile={
            **(stored.get("profile_metrics") or {}),
            "content_signals": stored["content_signals"],
        },
        doc_type=stored.get("document_type"),
        corpus_size=corpus_size or stored.get("corpus_size") or "medium",
        priority=priority or previous.get("priority") or "accuracy",
        budget=budget or previous.get("budget") or "moderate",
        **requirements,
    )
    project.analysis_result = {
        **stored,
        "recommendation": result,
        "recommended_config": recommended_config(result),
        "choices": choices_from(result),
    }
    project.updated_at = utcnow()
    await session.commit()
    return result
