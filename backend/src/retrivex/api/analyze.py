"""Document analysis endpoints (F-ANL-05): one file, a set of files, or a project."""

import functools
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import JSONResponse

from retrivex.analysis import service
from retrivex.analysis.report import Source
from retrivex.api.disconnect import while_connected
from retrivex.auth.deps import CurrentUser, DbSession, current_user, owned_or_404
from retrivex.config import Settings
from retrivex.db.models.project import Project
from retrivex.errors import AppError, ErrorCode
from retrivex.ingest.archive import REASON_TOO_LARGE, ArchiveRejected
from retrivex.ingest.validation import UploadRejected
from retrivex.providers.allowlist import check_llm_model
from retrivex.ratelimit import limit_model_calls
from retrivex.schemas.analysis import (
    AiAnalyzeRequest,
    Budget,
    CorpusAnalysis,
    FileAnalysis,
    Priority,
)
from retrivex.schemas.jobs import JobAccepted
from retrivex.services import ai_analyze, call_estimates

router = APIRouter(tags=["analysis"], dependencies=[Depends(current_user)])

PriorityQuery = Annotated[Priority, Query()]
BudgetQuery = Annotated[Budget, Query()]


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def _rejection(exc: UploadRejected) -> AppError:
    return AppError(
        ErrorCode.BAD_REQUEST,
        exc.message,
        status_code=exc.status_code,
        details={"reason": exc.reason},
    )


def _archive_rejection(exc: ArchiveRejected) -> AppError:
    status = 413 if exc.reason == REASON_TOO_LARGE else 400
    return AppError(
        ErrorCode.BAD_REQUEST, exc.message, status_code=status, details={"reason": exc.reason}
    )


@router.post("/analyze", response_model=FileAnalysis)
async def analyze_file(
    request: Request,
    user: CurrentUser,
    session: DbSession,
    file: Annotated[UploadFile, File()],
    priority: PriorityQuery = "accuracy",
    budget: BudgetQuery = "moderate",
) -> FileAnalysis:
    """Analyse one uploaded file. Nothing is stored. A ZIP is 400 (use `/analyze/corpus`, which
    analyses every entry); a file without text is 422."""
    await session.close()  # nothing is stored: give the connection back before extracting
    settings = _settings(request)
    name = (file.filename or "").lower()
    if name.endswith(".zip"):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "Use /analyze/corpus for ZIP archives; it analyses every entry",
            details={"reason": "zip_not_supported"},
        )

    async def analyse() -> tuple[Source, dict[str, Any]]:
        try:
            sources = await service.sources_from_upload(
                settings, user, file.filename, file, service.RequestBudget.from_settings(settings)
            )
        except UploadRejected as exc:
            raise _rejection(exc) from exc
        source: Source = sources[0]
        result = await service.analyze_single(settings, source, priority=priority, budget=budget)
        return source, result

    source, result = await while_connected(request, analyse())
    if result["status"] == "failed":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            str(result["error"]),
            details={
                "reason": "extraction_limit" if source.limited else "no_text",
                "filename": source.name,
            },
        )
    return FileAnalysis.model_validate(result)


@router.post("/analyze/corpus", response_model=CorpusAnalysis)
async def analyze_corpus(
    request: Request,
    user: CurrentUser,
    session: DbSession,
    files: Annotated[list[UploadFile], File()],
    priority: PriorityQuery = "accuracy",
    budget: BudgetQuery = "moderate",
) -> CorpusAnalysis:
    """Analyse several files together (ZIPs are expanded, one analysis per entry). Each file's
    problems are reported on it; when no file could be analysed the result has `status: failed`."""
    await session.close()  # nothing is stored: give the connection back before extracting
    settings = _settings(request)
    if len(files) > settings.zip_max_entries:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"At most {settings.zip_max_entries} files per request",
            details={"reason": "too_many_files"},
        )

    async def analyse() -> dict[str, Any]:
        sources: list[Source] = []
        spending = service.RequestBudget.from_settings(settings)
        for upload in files:
            try:
                sources.extend(
                    await service.sources_from_upload(
                        settings, user, upload.filename, upload, spending
                    )
                )
            except UploadRejected as exc:
                sources.append(Source(upload.filename or "(unnamed)", error=exc.message))
            except ArchiveRejected as exc:
                raise _archive_rejection(exc) from exc
        return await service.analyze_sources(settings, sources, priority=priority, budget=budget)

    result = await while_connected(request, analyse())
    return CorpusAnalysis.model_validate(result)


@router.post(
    "/projects/{project_id}/analyze",
    response_model=CorpusAnalysis,
    responses={
        202: {"model": JobAccepted, "description": "More than 5 documents: queued as a job"}
    },
)
async def analyze_project(
    project_id: uuid.UUID,
    request: Request,
    user: CurrentUser,
    session: DbSession,
    priority: PriorityQuery = "accuracy",
    budget: BudgetQuery = "moderate",
) -> CorpusAnalysis | JSONResponse:
    """Analyse the project's documents with its real size, `priority` and `budget`, and store the
    result on the project. Up to 5 documents run inline (200); more become a job (202 `{job_id}`)
    whose result is the same body."""
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    count = await service.document_count(session, project.id)
    if count == 0:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "The project has no documents to analyse",
            details={"reason": "no_documents"},
        )
    if count > service.INLINE_MAX_DOCUMENTS:
        job_id = await service.enqueue_project_analysis(
            session, user, project, priority=priority, budget=budget
        )
        return JSONResponse(
            status_code=202, content=JobAccepted(job_id=job_id).model_dump(mode="json")
        )
    result = await service.analyze_project(
        session,
        _settings(request),
        project,
        priority=priority,
        budget=budget,
        guard=functools.partial(while_connected, request),
    )
    return CorpusAnalysis.model_validate(result)


@router.post(
    "/projects/{project_id}/ai-analyze",
    response_model=JobAccepted,
    status_code=202,
    dependencies=[Depends(limit_model_calls)],
)
async def ai_analyze_project(
    project_id: uuid.UUID,
    request: Request,
    user: CurrentUser,
    session: DbSession,
    body: AiAnalyzeRequest | None = None,
) -> JobAccepted:
    """Profile the project's documents and choose a pipeline with the language model, as a job.
    Every run is added to `content_profile.analysis_history`. When the model fails the job still
    completes and its result says `source: fallback`."""
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    options = (body or AiAnalyzeRequest()).model_dump()
    settings = _settings(request)
    check_llm_model(settings, options["model"])
    await request.app.state.usage.require(user.id, 2 * call_estimates.paid_llm(settings))
    job_id = await ai_analyze.enqueue_ai_analysis(session, user, project, **options)
    return JobAccepted(job_id=job_id)
