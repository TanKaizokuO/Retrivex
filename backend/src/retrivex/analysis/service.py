"""Analysis orchestration: uploads, corpora and projects (F-ANL-05, PQ-11, PQ-12).

Uploaded files are streamed to a private, short-lived file (same validator and size cap as
ingestion), extracted in a capped child process, analysed and deleted. A ZIP is expanded and each
entry is analysed on its own; when every file fails the result has ``status: "failed"``. One
`RequestBudget` covers all files of a request. Heavy text work always runs through
``compute``: a worker thread for small texts, a capped child process for large ones. A project
analysis is stored on the project.
"""

import logging
import uuid
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any

import anyio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex import compute
from retrivex.analysis import report
from retrivex.config import Settings
from retrivex.db.models.document import Document
from retrivex.db.models.project import Project
from retrivex.db.models.user import User, utcnow
from retrivex.errors import AppError, ErrorCode
from retrivex.ingest import archive, storage
from retrivex.ingest.extraction import ExtractionError
from retrivex.ingest.isolated import (
    ExtractionCrashedError,
    ExtractionKilledError,
    ExtractionLimitError,
    Limits,
    TimeBudget,
    extract_isolated,
)
from retrivex.ingest.validation import (
    UploadRejected,
    UploadValidator,
    check_not_legacy_doc,
    detect_file_type,
    file_extension,
    sanitize_filename,
)
from retrivex.jobs import queue
from retrivex.jobs.worker import JobCancelledError, JobContext, register
from retrivex.services import project_jobs, project_state

logger = logging.getLogger(__name__)

JOB_KIND = "project.analyze"
INLINE_MAX_DOCUMENTS = 5  # more documents than this run as a job
MB = 1024 * 1024


# -- uploads --------------------------------------------------------------------------------------


@dataclass
class RequestBudget:
    """What one request may spend over all its files and archives."""

    zip_bytes: archive.ByteBudget  # uncompressed ZIP entries
    time: TimeBudget  # extraction
    max_text_chars: int  # extracted text held in memory
    zip_entries: archive.EntryBudget  # entries of any kind, checked before they are parsed
    text_chars: int = 0
    skipped_listed: int = 0  # skipped ZIP entries already named in the answer

    @classmethod
    def from_settings(cls, settings: Settings) -> "RequestBudget":
        return cls(
            zip_bytes=archive.ByteBudget(settings.zip_max_total_mb * MB),
            time=TimeBudget(settings.extraction_request_timeout_seconds),
            max_text_chars=settings.analyze_max_text_mb * MB,
            zip_entries=archive.EntryBudget(settings.zip_max_entries),
        )

    def over_text_limit(self, name: str) -> report.Source:
        limit_mb = self.max_text_chars / MB
        return report.Source(
            name,
            error=f"The request's files hold more than {limit_mb:g} MB of text",
            limited=True,
        )


async def _extract_stored(
    settings: Settings,
    user: User,
    name: str,
    file_type: str,
    reader: storage.ChunkReader,
    budget: RequestBudget,
    *,
    strict: bool = False,
) -> report.Source:
    """Store one file privately, extract its text, delete it.

    Extraction failures become the source's error. A rejected upload (legacy .doc, too large, bad
    content) is raised as `UploadRejected` when `strict`, otherwise it becomes the error too."""
    if budget.text_chars >= budget.max_text_chars:
        return budget.over_text_limit(name)
    try:
        check_not_legacy_doc(file_type)
        stored = await storage.store_stream(
            settings.upload_dir,
            owner_id=user.id,
            project_id=None,
            original_filename=name,
            reader=reader,
            validator=UploadValidator(file_type, settings.max_upload_size_mb * MB),
        )
    except UploadRejected as exc:
        if strict:
            raise
        return report.Source(name, error=exc.message)
    try:
        path = storage.resolve(settings.upload_dir, stored.key)
        extraction = await extract_isolated(
            path, file_type, name, Limits.from_settings(settings), budget=budget.time
        )
        if budget.text_chars + len(extraction.text) > budget.max_text_chars:
            return budget.over_text_limit(name)
        budget.text_chars += len(extraction.text)
        return report.Source(name, text=extraction.text)
    except ExtractionError as exc:
        return report.Source(name, error=str(exc), limited=isinstance(exc, ExtractionLimitError))
    except ExtractionKilledError as exc:
        return report.Source(name, error=str(exc), limited=True)  # likely the memory cap
    except (OSError, ValueError, ExtractionCrashedError):
        logger.warning("analysis extraction failed", extra={"file_type": file_type})
        return report.Source(name, error="The file could not be read")
    finally:
        await anyio.to_thread.run_sync(storage.delete_file, settings.upload_dir, stored.key)


async def _expand_zip(
    settings: Settings,
    user: User,
    zip_name: str,
    reader: storage.ChunkReader,
    budget: RequestBudget,
) -> list[report.Source]:
    """One source per ZIP entry (PQ-11); unreadable entries are failed sources."""
    stored = await storage.store_stream(
        settings.upload_dir,
        owner_id=user.id,
        project_id=None,
        original_filename=zip_name,
        reader=reader,
        validator=UploadValidator("zip", settings.max_upload_size_mb * MB),
    )
    sources: list[report.Source] = []
    try:
        path = storage.resolve(settings.upload_dir, stored.key)
        zf = await anyio.to_thread.run_sync(archive.open_archive, path, budget.zip_entries)
        with zf:
            plan = archive.plan_archive(
                zf,
                max_entries=settings.zip_max_entries,
                max_total_bytes=settings.zip_max_total_mb * MB,
                max_listed=archive.MAX_LISTED_SKIPPED - budget.skipped_listed,
            )
            budget.skipped_listed += len(plan.skipped)
            # Refuse before extracting what earlier archives of this request leave no room for.
            budget.zip_bytes.check(plan.declared_bytes)
            sources.extend(
                report.Source(f"{zip_name}/{s.path}", error=f"Skipped: {s.message}")
                for s in plan.skipped
            )
            if plan.omitted:
                sources.append(report.Source(zip_name, error=f"Skipped: {plan.omitted_message}"))
            for member in plan.members:
                label = f"{zip_name}/{member.path}"
                try:
                    stream = await anyio.to_thread.run_sync(archive.open_member, zf, member)
                except archive.OPEN_ENTRY_ERRORS:
                    sources.append(report.Source(label, error="Entry is corrupt or cannot be read"))
                    continue
                try:
                    sources.append(
                        (
                            await _extract_stored(
                                settings,
                                user,
                                member.name,
                                detect_file_type(member.name),
                                archive.MemberReader(stream, budget.zip_bytes),
                                budget,
                            )
                        ).renamed(label)
                    )
                except (*archive.CORRUPT_ENTRY_ERRORS, RecursionError):
                    sources.append(report.Source(label, error="Entry is corrupt or cannot be read"))
                finally:
                    await anyio.to_thread.run_sync(stream.close)
    finally:
        await anyio.to_thread.run_sync(storage.delete_file, settings.upload_dir, stored.key)
    return sources


async def sources_from_upload(
    settings: Settings,
    user: User,
    filename: str | None,
    reader: storage.ChunkReader,
    budget: RequestBudget,
) -> list[report.Source]:
    """Sources for one uploaded file (a ZIP gives one per entry). Raises `UploadRejected` for an
    unusable name; other per-file problems become failed sources."""
    name = sanitize_filename(filename)
    if name is None:
        raise UploadRejected(400, "missing_filename", "Filename is required")
    if file_extension(name) == ".zip":
        return await _expand_zip(settings, user, name, reader, budget)
    file_type = detect_file_type(name)
    return [await _extract_stored(settings, user, name, file_type, reader, budget, strict=True)]


# -- results --------------------------------------------------------------------------------------


async def analyze_sources(
    settings: Settings,
    sources: list[report.Source],
    *,
    priority: str,
    budget: str,
    file_count: int | None = None,
) -> dict[str, Any]:
    """The corpus result for ``sources``."""
    return await compute.analyze_corpus(
        settings, sources, priority=priority, budget=budget, file_count=file_count
    )


async def analyze_single(
    settings: Settings, source: report.Source, *, priority: str, budget: str
) -> dict[str, Any]:
    """The single-file result. A file without text is a 422-style failure for the caller."""
    if source.error is not None or not source.text.strip():
        return report.failed_file(source.name, source.error or report.NO_TEXT_MESSAGE)
    return await compute.analyze_text(
        settings, source.name, source.text, priority=priority, budget=budget
    )


async def profile(settings: Settings, text: str, doc_type: str | None) -> dict[str, Any]:
    return await compute.profile_of(settings, text, doc_type)


# -- projects -------------------------------------------------------------------------------------


async def project_sources(session: AsyncSession, project_id: uuid.UUID) -> list[report.Source]:
    """The project's documents in upload order; a document without text is a failed source."""
    rows = (
        await session.execute(
            select(
                Document.original_filename,
                Document.status,
                Document.extracted_text,
                Document.error,
            )
            .where(Document.project_id == project_id)
            .order_by(Document.created_at, Document.id)
        )
    ).all()
    sources: list[report.Source] = []
    for name, status, text, error in rows:
        if status == "ready" and text and text.strip():
            sources.append(report.Source(name, text=text))
        elif status == "failed":
            sources.append(report.Source(name, error=error or "Text extraction failed"))
        elif status in ("pending", "processing"):
            sources.append(report.Source(name, error="The document is still being processed"))
        else:
            sources.append(report.Source(name, error=report.NO_TEXT_MESSAGE))
    return sources


def _kept_selection(previous: dict[str, Any]) -> dict[str, Any]:
    """The paid AI selection, which a rule analysis does not replace. It carries the fingerprint
    of the corpus it was made for: one that differs from the analysis' own is stale."""
    selection = previous.get("ai_selection")
    if selection is None:
        return {}
    return {"ai_selection": {"corpus_fingerprint": previous.get("corpus_fingerprint"), **selection}}


async def _check_text_size(session: AsyncSession, settings: Settings, project: Project) -> None:
    """Refused before loading: the texts of a whole project are held in memory at once."""
    total = (
        await session.execute(
            select(func.coalesce(func.sum(func.length(Document.extracted_text)), 0)).where(
                Document.project_id == project.id
            )
        )
    ).scalar_one()
    if total > settings.analyze_max_text_mb * MB:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"The project holds more than {settings.analyze_max_text_mb} MB of text, too much to "
            "analyse at once",
            details={"reason": "too_much_text"},
        )


async def analyze_project(
    session: AsyncSession,
    settings: Settings,
    project: Project,
    *,
    priority: str,
    budget: str,
    ctx: JobContext | None = None,
    guard: Callable[[Coroutine[Any, Any, dict[str, Any]]], Awaitable[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Analyse every document of the project with its real size and the caller's priority and
    budget; store the result on the project unless every document failed.

    No transaction is open while computing. With ``ctx`` (a job) the computation stops when the
    job is cancelled, and nothing is stored once the job no longer holds its lease. A request
    passes ``guard``, which stops the computation, and nothing else, when its client has gone."""
    # Before anything is read: a document that changes from here on counts as changed.
    stamps = await project_state.document_stamps(session, project.id)
    await _check_text_size(session, settings, project)
    sources = await project_sources(session, project.id)
    if not sources:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "The project has no documents to analyse",
            details={"reason": "no_documents"},
        )
    await session.commit()  # give the connection back while computing
    work = analyze_sources(
        settings, sources, priority=priority, budget=budget, file_count=len(sources)
    )
    if ctx is not None:
        guard = ctx.abort_on_cancel
    result = await (work if guard is None else guard(work))
    result["project_id"] = str(project.id)
    if result["status"] != "failed":
        if ctx is not None and not await queue.lock_lease(session, ctx.job_id, ctx.lease):
            raise JobCancelledError(str(ctx.job_id))
        # Read again under a row lock: an AI analysis may have stored a selection meanwhile.
        found = await session.get(Project, project.id, with_for_update=True, populate_existing=True)
        if found is None:
            raise AppError(ErrorCode.NOT_FOUND, "Project not found")
        project = found
        kept = _kept_selection(project.analysis_result or {})
        project.analysis_result = {
            **kept,
            "corpus_fingerprint": result["corpus_fingerprint"],
            "document_type": result["document_type"],
            "corpus_size": result["corpus_size"],
            "recommendation": result["pipeline_recommendation"],
            "recommended_config": result["recommended_config"],
            "choices": result["choices"],
            "content_signals": result["content_signals"],
            "profile_metrics": result["profile_metrics"],
            "status": result["status"],
            "analyzed_count": result["analyzed_count"],
            "failed_count": result["failed_count"],
            "analyzed_at": result["analyzed_at"],
            project_state.STAMPS_KEY: stamps,
        }
        project.dominant_doc_type = result["document_type"]
        project.updated_at = utcnow()
        await session.commit()
    return result


async def document_count(session: AsyncSession, project_id: uuid.UUID) -> int:
    count = (
        await session.execute(
            select(func.count()).select_from(Document).where(Document.project_id == project_id)
        )
    ).scalar_one()
    return int(count)


async def enqueue_project_analysis(
    session: AsyncSession, user: User, project: Project, *, priority: str, budget: str
) -> uuid.UUID:
    await project_jobs.refuse_second_job(
        session, project.id, JOB_KIND, "An analysis of this project is already queued or running"
    )
    job = await queue.enqueue(
        session,
        owner_id=user.id,
        kind=JOB_KIND,
        payload={"project_id": str(project.id), "priority": priority, "budget": budget},
        max_attempts=1,
    )
    return job.id


@register(JOB_KIND)
async def analyze_project_job(ctx: JobContext) -> dict[str, Any] | None:
    """Payload `{project_id, priority, budget}`; the result is the project analysis."""
    project_id = uuid.UUID(str(ctx.payload["project_id"]))
    await ctx.raise_if_cancelled()
    await ctx.set_progress(10, "Loading documents")
    async with ctx.sessionmaker() as session:
        project = await session.get(Project, project_id)
        if project is None or project.owner_id != ctx.owner_id:
            raise AppError(ErrorCode.NOT_FOUND, "Project not found")
        await ctx.set_progress(30, "Analysing")
        result = await analyze_project(
            session,
            ctx.settings,
            project,
            priority=str(ctx.payload.get("priority", report.DEFAULT_PRIORITY)),
            budget=str(ctx.payload.get("budget", report.DEFAULT_BUDGET)),
            ctx=ctx,
        )
    await ctx.raise_if_cancelled()
    return result
