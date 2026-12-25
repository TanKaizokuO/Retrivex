"""What one user may keep: documents, the bytes of their files and extracted text, and datasets.

A check that admits something takes a per-user advisory lock which lasts until the caller commits
or rolls back, so two requests cannot both take the last place. Documents and datasets have a lock
each. A transaction that holds one is short: files are read, unpacked and written before it starts.
One that waits longer than `LOCK_WAIT_SECONDS` for it is refused (429 `busy`).

Lock order. A transaction that takes more than one of these takes them in this order:

1. the user's quota lock (`lock_documents` or `lock_datasets`);
2. the job's lease, which is the job's row (`queue.lock_lease`);
3. document rows;
4. the project row.

An upload takes its project row before it inserts documents, which no other transaction can see
yet. Chunk writes hold the project only through their foreign key. Deleting a project locks its
documents, in the order of their ids, before the delete takes the project row.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.config import Settings
from retrivex.db.models.dataset import TestDataset
from retrivex.db.models.document import Document
from retrivex.db.models.job import Job
from retrivex.errors import AppError, ErrorCode
from retrivex.ingest.validation import UploadRejected
from retrivex.jobs import queue

MB = 1024 * 1024
SYNTHESIS_KIND = "dataset.synthesize"  # the job kind that will add a dataset
LOCK_WAIT_SECONDS = 5
RETRY_AFTER_SECONDS = 5
_LOCK_NOT_AVAILABLE = "55P03"


@dataclass(frozen=True, slots=True)
class Usage:
    files: int
    bytes: int


async def _lock(session: AsyncSession, name: str, wait_seconds: int) -> None:
    await session.execute(text(f"SET LOCAL lock_timeout = '{int(wait_seconds)}s'"))
    try:
        await session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(name, 0))))
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != _LOCK_NOT_AVAILABLE:
            raise
        raise AppError(
            ErrorCode.RATE_LIMIT_EXCEEDED,
            "Your other requests are still being saved; try again in a moment",
            details={"reason": "busy"},
            headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
        ) from exc
    # The limit is for this lock only, not for the row locks taken after it.
    await session.execute(text("SET LOCAL lock_timeout TO DEFAULT"))


async def lock_documents(
    session: AsyncSession, user_id: uuid.UUID, *, wait_seconds: int = LOCK_WAIT_SECONDS
) -> None:
    """Held until the transaction ends, by whatever adds documents or extracted text."""
    await _lock(session, f"quota:{user_id}", wait_seconds)


async def lock_datasets(
    session: AsyncSession, user_id: uuid.UUID, *, wait_seconds: int = LOCK_WAIT_SECONDS
) -> None:
    """Held until the transaction ends, by whatever adds a dataset or queues one to be made."""
    await _lock(session, f"datasets:{user_id}", wait_seconds)


async def usage(session: AsyncSession, user_id: uuid.UUID) -> Usage:
    """Documents and stored bytes. Text counts at its stored (compressed) size, so nothing is
    decompressed to measure it."""
    kept = func.coalesce(Document.file_size_bytes, 0) + func.coalesce(
        func.pg_column_size(Document.extracted_text), 0
    )
    files, size = (
        await session.execute(
            select(func.count(), func.coalesce(func.sum(kept), 0)).where(
                Document.owner_id == user_id
            )
        )
    ).one()
    return Usage(files=files, bytes=int(size))


def room(settings: Settings, used: Usage) -> int:
    """The largest file that still fits; negative when no further document does."""
    if used.files >= settings.max_documents_per_user:
        return -1
    return settings.max_storage_mb_per_user * MB - used.bytes


def require_fits(settings: Settings, used: Usage, size: int) -> None:
    """413 `quota_exceeded` when one more document of `size` bytes would be over a limit."""
    if size <= room(settings, used):
        return
    if used.files >= settings.max_documents_per_user:
        limit = f"{settings.max_documents_per_user} documents"
    else:
        limit = f"{settings.max_storage_mb_per_user} MB of storage"
    raise UploadRejected(
        413, "quota_exceeded", f"Your limit of {limit} is reached; delete documents to upload more"
    )


async def text_over_limit(
    session: AsyncSession,
    settings: Settings,
    user_id: uuid.UUID,
    document_id: uuid.UUID,
    content: str,
) -> str | None:
    """Why `content` cannot be stored as the document's text, or None when it fits. Call it under
    `lock_documents` and store the text in the same transaction.

    The text is not stored yet, so it counts by its length in UTF-8, which is the most it can take
    (PostgreSQL may compress it). The document's old text no longer counts."""
    old = await session.scalar(
        select(func.coalesce(func.pg_column_size(Document.extracted_text), 0)).where(
            Document.id == document_id
        )
    )
    used = await usage(session, user_id)
    size = used.bytes - int(old or 0) + len(content.encode("utf-8", "surrogatepass"))
    if size <= settings.max_storage_mb_per_user * MB:
        return None
    return (
        f"The text of this document would pass your limit of {settings.max_storage_mb_per_user} "
        "MB of storage; delete documents and process it again"
    )


async def require_room(session: AsyncSession, settings: Settings, user_id: uuid.UUID) -> None:
    """Refuse a user who is already at a limit, before their upload is read. Takes no lock."""
    require_fits(settings, await usage(session, user_id), 1)


async def require_dataset_room(
    session: AsyncSession,
    settings: Settings,
    user_id: uuid.UUID,
    *,
    pending: str | None = None,
    own_job: uuid.UUID | None = None,
) -> None:
    """409 when the user is already at the dataset limit. Takes no lock. With ``pending``, each of
    the user's queued or running jobs of that kind, but ``own_job``, counts as the dataset it will
    add."""
    count = await session.scalar(
        select(func.count()).select_from(TestDataset).where(TestDataset.owner_id == user_id)
    )
    if pending is not None:
        others = [
            Job.owner_id == user_id,
            Job.kind == pending,
            Job.status.in_(queue.ACTIVE_STATUSES),
        ]
        if own_job is not None:
            others.append(Job.id != own_job)
        jobs = await session.scalar(select(func.count()).select_from(Job).where(*others))
        count = (count or 0) + (jobs or 0)
    if (count or 0) >= settings.max_datasets_per_user:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"Your limit of {settings.max_datasets_per_user} datasets is reached; "
            "delete one to add another",
            status_code=409,
            details={"reason": "dataset_limit"},
        )


async def reserve_dataset(
    session: AsyncSession,
    settings: Settings,
    user_id: uuid.UUID,
    *,
    wait_seconds: int = LOCK_WAIT_SECONDS,
    own_job: uuid.UUID | None = None,
) -> None:
    """Admit one more dataset; the caller adds it in this transaction. A queued or running
    synthesis keeps its place, except `own_job`, which is the caller."""
    await lock_datasets(session, user_id, wait_seconds=wait_seconds)
    await require_dataset_room(session, settings, user_id, pending=SYNTHESIS_KIND, own_job=own_job)
