"""Project counters: files, chunks and the dominant document type (F-PRJ-02)."""

import uuid
from collections import Counter
from collections.abc import Collection

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.db.models.document import Document
from retrivex.db.models.project import Project


async def chunk_counts(
    session: AsyncSession, document_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, int]:
    """Chunks per document. The `chunks` table arrives with chunking (P07), so this is 0 until then.

    Replace the body with a grouped count over `chunks.document_id`; callers already use it for
    both `chunk_count` on documents and `projects.total_chunks`.
    """
    return dict.fromkeys(document_ids, 0)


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
