"""What one user may keep: documents, the bytes of their files and extracted text, and datasets.

A check that admits something takes a per-user advisory lock which lasts until the caller commits
or rolls back, so two requests cannot both take the last place.
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.config import Settings
from retrivex.db.models.dataset import TestDataset
from retrivex.db.models.document import Document
from retrivex.errors import AppError, ErrorCode
from retrivex.ingest.validation import UploadRejected

MB = 1024 * 1024


@dataclass(frozen=True, slots=True)
class Usage:
    files: int
    bytes: int


async def _lock(session: AsyncSession, user_id: uuid.UUID) -> None:
    key = func.hashtextextended(f"quota:{user_id}", 0)
    await session.execute(select(func.pg_advisory_xact_lock(key)))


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


def _require_room(settings: Settings, used: Usage, size: int) -> None:
    if used.files >= settings.max_documents_per_user:
        limit = f"{settings.max_documents_per_user} documents"
    elif used.bytes + size > settings.max_storage_mb_per_user * MB:
        limit = f"{settings.max_storage_mb_per_user} MB of storage"
    else:
        return
    raise UploadRejected(
        413, "quota_exceeded", f"Your limit of {limit} is reached; delete documents to upload more"
    )


async def require_room(session: AsyncSession, settings: Settings, user_id: uuid.UUID) -> None:
    """Refuse a user who is already at a limit, before their upload is read. Takes no lock."""
    _require_room(settings, await usage(session, user_id), 1)


async def reserve(session: AsyncSession, settings: Settings, user_id: uuid.UUID, size: int) -> None:
    """Admit one more file of `size` bytes; the caller adds its row in this transaction."""
    await _lock(session, user_id)
    _require_room(settings, await usage(session, user_id), size)


async def require_dataset_room(
    session: AsyncSession, settings: Settings, user_id: uuid.UUID
) -> None:
    """409 when the user is already at the dataset limit. Takes no lock."""
    count = await session.scalar(
        select(func.count()).select_from(TestDataset).where(TestDataset.owner_id == user_id)
    )
    if (count or 0) >= settings.max_datasets_per_user:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"Your limit of {settings.max_datasets_per_user} datasets is reached; "
            "delete one to add another",
            status_code=409,
            details={"reason": "dataset_limit"},
        )


async def reserve_dataset(session: AsyncSession, settings: Settings, user_id: uuid.UUID) -> None:
    """Admit one more dataset; the caller adds it in this transaction."""
    await _lock(session, user_id)
    await require_dataset_room(session, settings, user_id)
