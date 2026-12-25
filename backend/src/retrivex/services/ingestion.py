"""Document ingestion: single files, folder batches and ZIP archives (F-DOC-01..05, F-DOC-08).

Everything here validates and stores with the P05 building blocks (`UploadValidator`,
`storage.store_stream`) and records each document as `pending` together with a `document.process`
job, in the caller's transaction. No FastAPI imports: routers translate `UploadRejected` and
`ArchiveRejected` into the error envelope.
"""

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import anyio
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.config import Settings
from retrivex.db.models.document import Document
from retrivex.db.models.user import User
from retrivex.ingest import archive, storage
from retrivex.ingest.validation import (
    UploadRejected,
    UploadValidator,
    check_not_legacy_doc,
    detect_file_type,
    file_extension,
    sanitize_filename,
)
from retrivex.jobs import queue
from retrivex.services import project_stats, quota

logger = logging.getLogger(__name__)

PROCESS_JOB_KIND = "document.process"
MB = 1024 * 1024


@dataclass(frozen=True)
class Failure:
    """A file or member that could not be stored."""

    filename: str
    reason: str
    message: str


@dataclass
class IngestResult:
    documents: list[Document] = field(default_factory=list)
    failed: list[Failure] = field(default_factory=list)
    skipped: list[Failure] = field(default_factory=list)


async def _delete_keys(settings: Settings, keys: Sequence[str]) -> None:
    for key in keys:
        await anyio.to_thread.run_sync(storage.delete_file, settings.upload_dir, key)


async def enqueue_processing(
    session: AsyncSession, owner_id: uuid.UUID, document_id: uuid.UUID
) -> uuid.UUID:
    """Queue `document.process` inside the caller's transaction; returns the job id."""
    job = await queue.enqueue(
        session,
        owner_id=owner_id,
        kind=PROCESS_JOB_KIND,
        payload={"document_id": str(document_id)},
        commit=False,
    )
    return job.id


async def lock_and_check_active(session: AsyncSession, document: Document) -> bool:
    """Lock the document row (so two reprocess calls cannot both queue) and report whether a job
    for it is still queued or running. Its stored status does not decide this."""
    await session.refresh(document, with_for_update=True)
    return await queue.has_active_job(session, PROCESS_JOB_KIND, "document_id", str(document.id))


async def store_document(
    session: AsyncSession,
    settings: Settings,
    user: User,
    *,
    project_id: uuid.UUID | None,
    filename: str | None,
    reader: storage.ChunkReader,
    doc_metadata: dict[str, Any] | None = None,
) -> Document:
    """Validate, store and record one file as `pending`, with its processing job queued.

    Flushes but does not commit. Raises `UploadRejected` (nothing stored), also when the user has
    no room for it. If the flush fails the stored file is removed before the error propagates.
    """
    original = sanitize_filename(filename)
    if original is None:
        raise UploadRejected(400, "missing_filename", "Filename is required")
    file_type = detect_file_type(original)
    check_not_legacy_doc(file_type)
    stored = await storage.store_stream(
        settings.upload_dir,
        owner_id=user.id,
        project_id=project_id,
        original_filename=original,
        reader=reader,
        validator=UploadValidator(file_type, settings.max_upload_size_mb * MB),
    )
    document = Document(
        owner_id=user.id,
        project_id=project_id,
        filename=stored.stored_name,
        original_filename=original,
        file_path=stored.key,
        file_type=file_type,
        file_size_bytes=stored.size,
        sha256=stored.sha256,
        doc_metadata=doc_metadata or {},
        status="pending",
        is_processed=False,
    )
    try:
        await quota.reserve(session, settings, user.id, stored.size)
        session.add(document)
        await session.flush()
        await enqueue_processing(session, user.id, document.id)
    except BaseException:
        await _delete_keys(settings, [stored.key])
        raise
    return document


async def commit_documents(
    session: AsyncSession,
    settings: Settings,
    project_id: uuid.UUID | None,
    documents: Sequence[Document],
) -> None:
    """Recompute the project counters and commit; on failure roll back and remove the files."""
    keys = [d.file_path for d in documents]
    try:
        if project_id is not None:
            await project_stats.recompute(session, project_id)
        await session.commit()
    except BaseException:
        await session.rollback()
        await _delete_keys(settings, keys)
        raise


async def upload_one(
    session: AsyncSession,
    settings: Settings,
    user: User,
    *,
    project_id: uuid.UUID | None,
    filename: str | None,
    reader: storage.ChunkReader,
) -> Document:
    document = await store_document(
        session, settings, user, project_id=project_id, filename=filename, reader=reader
    )
    await commit_documents(session, settings, project_id, [document])
    return document


async def ingest_batch(
    session: AsyncSession,
    settings: Settings,
    user: User,
    *,
    project_id: uuid.UUID | None,
    files: Sequence[tuple[str | None, storage.ChunkReader]],
) -> IngestResult:
    """Folder / multi-file upload: each file follows the single-file rules independently; a
    failure is reported, never silently dropped (F-DOC-05)."""
    result = IngestResult()
    try:
        for filename, reader in files:
            try:
                document = await store_document(
                    session, settings, user, project_id=project_id, filename=filename, reader=reader
                )
            except UploadRejected as exc:
                result.failed.append(Failure(filename or "", exc.reason, exc.message))
                continue
            result.documents.append(document)
    except BaseException:
        await session.rollback()
        await _delete_keys(settings, [d.file_path for d in result.documents])
        raise
    if result.documents:
        await commit_documents(session, settings, project_id, result.documents)
    return result


async def ingest_zip(
    session: AsyncSession,
    settings: Settings,
    user: User,
    *,
    project_id: uuid.UUID | None,
    filename: str | None,
    reader: storage.ChunkReader,
) -> IngestResult:
    """Expand an uploaded ZIP into one document per member (F-DOC-04).

    The archive itself is stored only while it is read and then removed. Raises `UploadRejected`
    (bad name or content, too large) or `archive.ArchiveRejected` (unreadable, expands past
    `zip_max_total_mb`); in both cases nothing is kept.
    """
    original = sanitize_filename(filename)
    if original is None:
        raise UploadRejected(400, "missing_filename", "Filename is required")
    if file_extension(original) != ".zip":
        raise UploadRejected(400, "not_a_zip", "File must be a .zip archive")
    stored = await storage.store_stream(
        settings.upload_dir,
        owner_id=user.id,
        project_id=project_id,
        original_filename=original,
        reader=reader,
        validator=UploadValidator("zip", settings.max_upload_size_mb * MB),
    )
    result = IngestResult()
    try:
        path = storage.resolve(settings.upload_dir, stored.key)
        await _extract_members(session, settings, user, project_id, original, path, result)
    except BaseException:
        await session.rollback()
        await _delete_keys(settings, [d.file_path for d in result.documents])
        raise
    finally:
        await _delete_keys(settings, [stored.key])
    if result.documents:
        await commit_documents(session, settings, project_id, result.documents)
    return result


async def _extract_members(
    session: AsyncSession,
    settings: Settings,
    user: User,
    project_id: uuid.UUID | None,
    zip_name: str,
    path: Any,
    result: IngestResult,
) -> None:
    entries = archive.EntryBudget(settings.zip_max_entries)
    zf = await anyio.to_thread.run_sync(archive.open_archive, path, entries)
    with zf:
        plan = archive.plan_archive(
            zf,
            max_entries=settings.zip_max_entries,
            max_total_bytes=settings.zip_max_total_mb * MB,
        )
        result.skipped.extend(Failure(s.path, s.reason, s.message) for s in plan.skipped)
        if plan.omitted:
            result.skipped.append(
                Failure(zip_name, archive.REASON_NOT_LISTED, plan.omitted_message)
            )
        budget = archive.ByteBudget(settings.zip_max_total_mb * MB)
        for member in plan.members:
            try:
                stream = await anyio.to_thread.run_sync(archive.open_member, zf, member)
            except archive.OPEN_ENTRY_ERRORS as exc:
                result.failed.append(_corrupt(member, exc))
                continue
            try:
                document = await store_document(
                    session,
                    settings,
                    user,
                    project_id=project_id,
                    filename=member.name,
                    reader=archive.MemberReader(stream, budget),
                    doc_metadata={"source_zip": zip_name, "zip_path": member.path},
                )
            except UploadRejected as exc:
                result.failed.append(Failure(member.path, exc.reason, exc.message))
            except archive.CORRUPT_ENTRY_ERRORS as exc:
                result.failed.append(_corrupt(member, exc))
            else:
                result.documents.append(document)
            finally:
                await anyio.to_thread.run_sync(stream.close)


def _corrupt(member: archive.Member, exc: Exception) -> Failure:
    logger.warning("zip member failed", extra={"error_type": type(exc).__name__})
    return Failure(member.path, archive.REASON_CORRUPT, "Entry is corrupt or cannot be read")
