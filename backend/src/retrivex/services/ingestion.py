"""Document ingestion: single files, folder batches and ZIP archives (F-DOC-01..05, F-DOC-08).

Everything here validates and stores with the P05 building blocks (`UploadValidator`,
`storage.store_stream`) and records each document as `pending` together with a `document.process`
job. A request has two steps, so that it holds neither the quota lock nor a database connection
while its files are written: first every file is read, validated and written; then one short
transaction takes the lock, admits the files in order and adds their rows and jobs. An unexpected
error leaves no file without a row and no row without a file. No FastAPI imports: routers
translate `UploadRejected` and `ArchiveRejected` into the error envelope.
"""

import asyncio
import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import anyio
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.config import Settings
from retrivex.db.models.document import Document
from retrivex.db.models.project import Project
from retrivex.db.models.user import User
from retrivex.errors import AppError, ErrorCode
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
    with anyio.CancelScope(shield=True):  # also when the request is being cancelled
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


class _Staging:
    """The files of one request, written to disk before their rows are added."""

    def __init__(
        self,
        settings: Settings,
        owner_id: uuid.UUID,
        project_id: uuid.UUID | None,
        used: quota.Usage,
    ) -> None:
        self.settings = settings
        self.owner_id = owner_id
        self.project_id = project_id
        # Read without the lock: enough to stop writing what cannot be admitted anyway.
        self.used = used
        self._order = 0
        self.stored: list[tuple[int, str, Document]] = []  # (place, name if refused, row)
        self.refused: list[tuple[int, Failure]] = []

    def refuse(self, name: str, reason: str, message: str, place: int | None = None) -> None:
        self.refused.append(
            (self._next() if place is None else place, Failure(name, reason, message))
        )

    def _next(self) -> int:
        self._order += 1
        return self._order

    async def write(
        self,
        filename: str | None,
        reader: storage.ChunkReader,
        doc_metadata: dict[str, Any] | None = None,
        *,
        name: str | None = None,
    ) -> None:
        """Validate and store one file. Raises `UploadRejected` (nothing kept), also when the
        user has no room for it; `name` is what a refusal calls it."""
        place = self._next()
        original = sanitize_filename(filename)
        if original is None:
            raise UploadRejected(400, "missing_filename", "Filename is required")
        file_type = detect_file_type(original)
        check_not_legacy_doc(file_type)
        try:
            stored = await storage.store_stream(
                self.settings.upload_dir,
                owner_id=self.owner_id,
                project_id=self.project_id,
                original_filename=original,
                reader=reader,
                validator=UploadValidator(file_type, self.settings.max_upload_size_mb * MB),
                keep_bytes=quota.room(self.settings, self.used),
            )
        except storage.NotKept as exc:
            quota.require_fits(self.settings, self.used, exc.size)  # raises: it was not kept
            raise
        document = Document(
            owner_id=self.owner_id,
            project_id=self.project_id,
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
        self.stored.append((place, name or filename or "", document))
        self.used = quota.Usage(self.used.files + 1, self.used.bytes + stored.size)

    async def discard(self) -> None:
        await _delete_keys(self.settings, [d.file_path for _, _, d in self.stored])

    async def admit(self, session: AsyncSession) -> list[Document]:
        """One transaction: the quota lock, then in order each file that still fits, with its row
        and processing job; committed. A file that no longer fits is deleted and listed as
        refused. On an error before the commit nothing is kept."""
        if not self.stored:
            return []
        try:
            await quota.lock_documents(session, self.owner_id)
            if self.project_id is not None:
                await _keep_project(session, self.project_id)
            used = await quota.usage(session, self.owner_id)
            admitted: list[Document] = []
            for place, name, document in self.stored:
                try:
                    quota.require_fits(self.settings, used, document.file_size_bytes or 0)
                except UploadRejected as exc:
                    await _delete_keys(self.settings, [document.file_path])
                    self.refuse(name, exc.reason, exc.message, place)
                    continue
                admitted.append(document)
                used = quota.Usage(used.files + 1, used.bytes + (document.file_size_bytes or 0))
            session.add_all(admitted)
            await session.flush()
            for document in admitted:
                await enqueue_processing(session, self.owner_id, document.id)
            if self.project_id is not None and admitted:
                await project_stats.recompute(session, self.project_id)
        except BaseException:
            await session.rollback()
            await self.discard()
            raise
        await self._commit(session, admitted)
        return admitted

    async def _commit(self, session: AsyncSession, admitted: list[Document]) -> None:
        """Commit, through a cancel: once the database has the rows their files must stay. A
        commit that fails may still have reached it, so only files without a row are deleted."""
        # Read now: a failed commit expires the rows.
        files = {document.id: document.file_path for document in admitted}
        committing = asyncio.ensure_future(session.commit())
        cancelled = False
        while not committing.done():
            try:
                await asyncio.wait({committing})  # leaves the commit running when cancelled
            except asyncio.CancelledError:
                cancelled = True
        error = committing.exception()
        if error is not None:
            with anyio.CancelScope(shield=True):
                await self._delete_unstored(session, files)
        if cancelled:
            raise asyncio.CancelledError
        if error is not None:
            raise error

    async def _delete_unstored(self, session: AsyncSession, files: dict[uuid.UUID, str]) -> None:
        try:
            await session.rollback()
            found = set(
                (
                    await session.execute(select(Document.id).where(Document.id.in_(list(files))))
                ).scalars()
            )
            await session.rollback()
        except (SQLAlchemyError, OSError) as exc:
            logger.warning(
                "upload commit unconfirmed, files kept", extra={"error_type": type(exc).__name__}
            )
            return
        await _delete_keys(self.settings, [key for i, key in files.items() if i not in found])

    async def result(self, session: AsyncSession, skipped: list[Failure]) -> IngestResult:
        documents = await self.admit(session)
        failed = [failure for _, failure in sorted(self.refused, key=lambda item: item[0])]
        return IngestResult(documents=documents, failed=failed, skipped=skipped)


async def _keep_project(session: AsyncSession, project_id: uuid.UUID) -> None:
    """The project the files go to may have been deleted while they were written. Held until the
    commit, so that it cannot be deleted under the insert either."""
    project = await session.get(
        Project,
        project_id,
        with_for_update={"read": True, "key_share": True},
        populate_existing=True,
    )
    if project is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "Project not found",
            details={"resource": "project", "id": str(project_id)},
        )


async def _begin(
    session: AsyncSession, settings: Settings, owner_id: uuid.UUID, project_id: uuid.UUID | None
) -> _Staging:
    """End the request's reading transaction: no connection is held while files are written."""
    await session.commit()
    used = await quota.usage(session, owner_id)
    await session.commit()
    return _Staging(settings, owner_id, project_id, used)


async def upload_one(
    session: AsyncSession,
    settings: Settings,
    user: User,
    *,
    project_id: uuid.UUID | None,
    filename: str | None,
    reader: storage.ChunkReader,
) -> Document:
    staging = await _begin(session, settings, user.id, project_id)
    await staging.write(filename, reader)
    admitted = await staging.admit(session)
    if not admitted:  # the room went to another request while this one was written
        refusal = staging.refused[0][1]
        raise UploadRejected(413, refusal.reason, refusal.message)
    return admitted[0]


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
    staging = await _begin(session, settings, user.id, project_id)
    try:
        for filename, reader in files:
            try:
                await staging.write(filename, reader)
            except UploadRejected as exc:
                staging.refuse(filename or "", exc.reason, exc.message)
    except BaseException:
        await staging.discard()
        raise
    return await staging.result(session, [])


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
    staging = await _begin(session, settings, user.id, project_id)
    stored = await storage.store_stream(
        settings.upload_dir,
        owner_id=user.id,
        project_id=project_id,
        original_filename=original,
        reader=reader,
        validator=UploadValidator("zip", settings.max_upload_size_mb * MB),
    )
    skipped: list[Failure] = []
    try:
        path = storage.resolve(settings.upload_dir, stored.key)
        await _extract_members(settings, original, path, staging, skipped)
    except BaseException:
        await staging.discard()
        raise
    finally:
        await _delete_keys(settings, [stored.key])
    return await staging.result(session, skipped)


async def _extract_members(
    settings: Settings,
    zip_name: str,
    path: Any,
    staging: _Staging,
    skipped: list[Failure],
) -> None:
    entries = archive.EntryBudget(settings.zip_max_entries)
    zf = await anyio.to_thread.run_sync(archive.open_archive, path, entries)
    with zf:
        plan = archive.plan_archive(
            zf,
            max_entries=settings.zip_max_entries,
            max_total_bytes=settings.zip_max_total_mb * MB,
        )
        skipped.extend(Failure(s.path, s.reason, s.message) for s in plan.skipped)
        if plan.omitted:
            skipped.append(Failure(zip_name, archive.REASON_NOT_LISTED, plan.omitted_message))
        budget = archive.ByteBudget(settings.zip_max_total_mb * MB)
        for member in plan.members:
            try:
                stream = await anyio.to_thread.run_sync(archive.open_member, zf, member)
            except archive.OPEN_ENTRY_ERRORS as exc:
                staging.refuse(member.path, *_corrupt(exc))
                continue
            try:
                await staging.write(
                    member.name,
                    archive.MemberReader(stream, budget),
                    {"source_zip": zip_name, "zip_path": member.path},
                    name=member.path,
                )
            except UploadRejected as exc:
                staging.refuse(member.path, exc.reason, exc.message)
            except archive.CORRUPT_ENTRY_ERRORS as exc:
                staging.refuse(member.path, *_corrupt(exc))
            finally:
                await anyio.to_thread.run_sync(stream.close)


def _corrupt(exc: Exception) -> tuple[str, str]:
    logger.warning("zip member failed", extra={"error_type": type(exc).__name__})
    return archive.REASON_CORRUPT, "Entry is corrupt or cannot be read"
