"""What the project page must know about the stored chunks, the files and the analysis.

The project is asked for often, so these are cheap queries: no document or chunk text is read into
the process and nothing is asked per file.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Protocol

from sqlalchemy import ColumnElement, case, distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.chunking.registry import get_spec
from retrivex.db.models.chunk import Chunk
from retrivex.db.models.document import Document
from retrivex.schemas.projects import ChunkSettingsOut

# Kept on `Project.analysis_result`: per document id, its `updated_at` and the digest of the text
# that could be analysed (None when it had none).
STAMPS_KEY = "document_stamps"
UNPROCESSED = ("pending", "processing")
# The settings a chunk row holds (`base_method` in its metadata).
RECORDED = {"chunk_size", "overlap", "base_method"}


class DocumentVersion(Protocol):
    @property
    def id(self) -> uuid.UUID: ...
    @property
    def updated_at(self) -> datetime: ...


def _digest() -> ColumnElement[str | None]:
    """Computed by the database, so the text stays there."""
    return case((Document.status == "ready", func.md5(Document.extracted_text)), else_=None)


def _fully_recorded(method: str, base_method: str | None) -> bool:
    """Whether two chunkings with these recorded values must have made the same chunks."""
    specs = [get_spec(name) for name in (method, base_method) if name is not None]
    return all(set(spec.params) <= RECORDED and not spec.needs_llm for spec in specs)


async def chunk_settings(session: AsyncSession, project_id: uuid.UUID) -> list[ChunkSettingsOut]:
    """The settings the project's stored chunks were made with, the most common first."""
    base = Chunk.chunk_metadata["base_method"].astext
    keys = (Chunk.chunking_method, base, Chunk.chunk_size, Chunk.chunk_overlap)
    rows = await session.execute(
        select(*keys, func.count(distinct(Chunk.document_id)), func.count())
        .where(Chunk.project_id == project_id)
        .group_by(*keys)
        .order_by(func.count().desc(), *keys)
    )
    return [
        ChunkSettingsOut(
            method=method,
            base_method=base_method,
            chunk_size=size,
            overlap=overlap,
            files=files,
            chunks=chunks,
            fully_recorded=_fully_recorded(method, base_method),
        )
        for method, base_method, size, overlap, files, chunks in rows.all()
    ]


async def document_stamps(
    session: AsyncSession, project_id: uuid.UUID
) -> dict[str, list[str | None]]:
    """What an analysis that starts now will read. Take it before reading the texts: a document
    that changes in between then counts as changed."""
    rows = await session.execute(
        select(Document.id, Document.updated_at, _digest()).where(Document.project_id == project_id)
    )
    return {str(id_): [updated.isoformat(), digest] for id_, updated, digest in rows.all()}


async def documents_changed(
    session: AsyncSession,
    documents: Sequence[DocumentVersion],
    analysis: dict[str, Any] | None,
) -> bool | None:
    """Whether the documents (ids and text) differ from those the analysis read. None: unknown,
    because there is no analysis or it was stored without stamps."""
    stamps = (analysis or {}).get(STAMPS_KEY)
    if stamps is None:
        return None
    if {str(d.id) for d in documents} != set(stamps):
        return True
    # A row that was not touched since has the same text; only the others are compared.
    touched = [d.id for d in documents if stamps[str(d.id)][0] != d.updated_at.isoformat()]
    if not touched:
        return False
    rows = await session.execute(select(Document.id, _digest()).where(Document.id.in_(touched)))
    return any(digest != stamps[str(id_)][1] for id_, digest in rows.all())
