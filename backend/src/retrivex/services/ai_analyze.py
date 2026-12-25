"""The `project.ai_analyze` job: rule analysis, LLM corpus profile (F-ANL-06) and LLM pipeline
selection (F-REC-09), stored on the project.

The latest selection is `analysis_result.ai_selection` (with the `corpus_fingerprint` it was made
for; a later rule analysis keeps it); the latest profile is `content_profile`,
whose `analysis_history` keeps one compact entry per run (newest last, `HISTORY_LIMIT` at most).
"""

import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.analysis import profiler_llm
from retrivex.analysis import service as analysis_service
from retrivex.analysis.report import DEFAULT_BUDGET, DEFAULT_PRIORITY
from retrivex.db.models.project import Project
from retrivex.db.models.user import User, utcnow
from retrivex.errors import AppError, ErrorCode
from retrivex.jobs import queue
from retrivex.jobs.worker import JobContext, register
from retrivex.providers.errors import ProviderUnavailable
from retrivex.providers.llm.base import LLM, get_llm
from retrivex.recommend import selector_llm, vocabulary
from retrivex.services import project_jobs

logger = logging.getLogger(__name__)

JOB_KIND = "project.ai_analyze"
HISTORY_LIMIT = 20


async def enqueue_ai_analysis(
    session: AsyncSession,
    user: User,
    project: Project,
    *,
    model: str | None,
    priority: str | None,
    budget: str | None,
) -> uuid.UUID:
    """400 when the project has no documents."""
    if await analysis_service.document_count(session, project.id) == 0:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "The project has no documents to analyse",
            details={"reason": "no_documents"},
        )
    previous = (project.analysis_result or {}).get("recommendation") or {}
    await project_jobs.refuse_second_job(
        session,
        project.id,
        JOB_KIND,
        "An AI analysis of this project is already queued or running",
    )
    job = await queue.enqueue(
        session,
        owner_id=user.id,
        kind=JOB_KIND,
        payload={
            "project_id": str(project.id),
            "model": model,
            "priority": priority or previous.get("priority") or DEFAULT_PRIORITY,
            "budget": budget or previous.get("budget") or DEFAULT_BUDGET,
        },
        max_attempts=1,
    )
    return job.id


def history_entry(
    analysis: dict[str, Any], profile: profiler_llm.ProfileResult, selection: dict[str, Any]
) -> dict[str, Any]:
    """What is kept of one run: ids and numbers only, so the history stays small."""
    return {
        "analyzed_at": utcnow().isoformat(),
        "corpus_fingerprint": analysis["corpus_fingerprint"],
        "document_type": analysis["document_type"],
        "provider": selection["provider"],
        "model": selection["model"],
        "profile_source": profile.source,
        "selection_source": selection["source"],
        "priority": selection["priority"],
        "budget": selection["budget"],
        "primaries": {
            stage: next(i["id"] for i in items if i["is_primary"])
            for stage, items in selection["stages"].items()
        },
        "overall_confidence": selection["overall_confidence"],
        "rejected_count": len(selection["rejected"]),
    }


async def _locked_project(session: AsyncSession, project_id: uuid.UUID) -> Project | None:
    return (
        await session.execute(
            select(Project)
            .where(Project.id == project_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


@register(JOB_KIND)
async def ai_analyze_project(ctx: JobContext) -> dict[str, Any] | None:
    """Payload `{project_id, model, priority, budget}`.

    Result: `{project_id, status, corpus_fingerprint, profile, selection, skipped_documents,
    analyzed_at, history_length}`. `status` is `partial` when a document was skipped (each one is
    listed). A model failure does not fail the job: `profile.source` / `selection.source` say
    `fallback`. No analysable document fails it.
    """
    project_id = uuid.UUID(str(ctx.payload["project_id"]))
    model = ctx.payload.get("model")
    priority = str(ctx.payload.get("priority") or DEFAULT_PRIORITY)
    budget = str(ctx.payload.get("budget") or DEFAULT_BUDGET)
    await ctx.raise_if_cancelled()
    await ctx.set_progress(10, "Analysing documents")
    async with ctx.sessionmaker() as session:
        project = await session.get(Project, project_id)
        if project is None or project.owner_id != ctx.owner_id:
            raise AppError(ErrorCode.NOT_FOUND, "Project not found")
        analysis = await analysis_service.analyze_project(
            session, ctx.settings, project, priority=priority, budget=budget, ctx=ctx
        )
        sources = await analysis_service.project_sources(session, project_id)
    if analysis["status"] == "failed":
        raise AppError(ErrorCode.BAD_REQUEST, "No document could be analysed")

    doc_types = {
        f["filename"]: f["document_type"] for f in analysis["files"] if f["status"] == "ok"
    }
    docs = [
        profiler_llm.SampleDoc(s.name, s.text, doc_types[s.name])
        for s in sources
        if s.error is None and s.name in doc_types
    ]
    skipped = [
        {"filename": f["filename"], "error": f["error"]}
        for f in analysis["files"]
        if f["status"] != "ok"
    ]
    llm: LLM | None = None
    llm_error: str | None = None
    try:
        llm = get_llm(ctx.settings)
    except ProviderUnavailable:
        llm_error = "not_configured"

    await ctx.raise_if_cancelled()
    await ctx.set_progress(40, "Profiling")
    profile = await profiler_llm.profile_corpus(
        llm,
        docs,
        signals=analysis["content_signals"],
        doc_type=analysis["document_type"],
        file_count=analysis["file_count"],
        model=model,
        llm_error=llm_error,
    )
    await ctx.raise_if_cancelled()
    await ctx.set_progress(70, "Selecting techniques")
    selection = await selector_llm.select_pipeline(
        llm,
        vocabulary.build(ctx.settings),
        profile=profile.profile,
        signals=analysis["content_signals"],
        metrics=analysis["profile_metrics"],
        doc_type=analysis["document_type"],
        file_count=analysis["file_count"],
        corpus_size=analysis["corpus_size"],
        priority=priority,
        budget=budget,
        model=model,
        llm_error=llm_error,
    )
    selection["corpus_fingerprint"] = analysis["corpus_fingerprint"]
    await ctx.raise_if_cancelled()

    async with ctx.sessionmaker() as session:
        project = await _locked_project(session, project_id)
        if project is None:
            raise AppError(ErrorCode.NOT_FOUND, "Project not found")
        history = list((project.content_profile or {}).get("analysis_history") or [])
        history = [*history, history_entry(analysis, profile, selection)][-HISTORY_LIMIT:]
        project.content_profile = {
            **profile.profile,
            "source": profile.source,
            "analysis_history": history,
        }
        project.analysis_result = {**(project.analysis_result or {}), "ai_selection": selection}
        project.updated_at = utcnow()
        await session.commit()
    logger.info(
        "ai analysis done",
        extra={
            "project_id": str(project_id),
            "documents": len(docs),
            "profile_source": profile.source,
            "selection_source": selection["source"],
        },
    )
    return {
        "project_id": str(project_id),
        "status": "partial" if skipped else "ok",
        "corpus_fingerprint": analysis["corpus_fingerprint"],
        "profile": profile.as_dict(),
        "selection": selection,
        "skipped_documents": skipped,
        "analyzed_at": history[-1]["analyzed_at"],
        "history_length": len(history),
    }
