"""Project counters: files, chunks and the dominant document type (F-PRJ-02)."""

import uuid
from collections import Counter
from collections.abc import Collection

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.db.models.chunk import Chunk
from retrivex.db.models.document import Document
from retrivex.db.models.project import Project


async def chunk_counts(
    session: AsyncSession, document_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, int]:
    """Stored chunks per document (0 for a document without chunks)."""
    counts = dict.fromkeys(document_ids, 0)
    if not counts:
        return counts
    rows = await session.execute(
        select(Chunk.document_id, func.count())
        .where(Chunk.document_id.in_(list(counts)))
        .group_by(Chunk.document_id)
    )
    for document_id, count in rows:
        counts[document_id] = count
    return counts


async def recompute(session: AsyncSession, project_id: uuid.UUID) -> None:
    """Recompute `total_files`, `total_chunks` and `dominant_doc_type` from the project's rows.

    Flushes pending changes first and does not commit; the caller owns the transaction.
    """
    await session.flush()
    project = await session.get(Project, project_id)
    if project is None:
        return
    rows = (
        await session.execute(
            select(Document.id, Document.file_type).where(Document.project_id == project_id)
        )
    ).all()
    counts = await chunk_counts(session, [row.id for row in rows])
    types = Counter(row.file_type for row in rows)
    project.total_files = len(rows)
    project.total_chunks = sum(counts.values())
    # Most frequent type; ties break alphabetically so the value is deterministic.
    project.dominant_doc_type = min(types, key=lambda t: (-types[t], t)) if types else None
