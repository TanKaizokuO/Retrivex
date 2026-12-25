"""Chunk runs, browsing and similarity search (F-CHK-02, F-CHK-14, F-CHK-15)."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.auth.deps import CurrentUser, DbSession, current_user, owned_or_404
from retrivex.config import Settings
from retrivex.db.models.chunk import Chunk, ChunkEmbedding
from retrivex.db.models.document import Document
from retrivex.db.models.project import Project
from retrivex.errors import AppError, ErrorCode
from retrivex.providers.allowlist import check_embedding_model
from retrivex.providers.embeddings import catalogue
from retrivex.providers.embeddings.base import get_embedder
from retrivex.ratelimit import check_model_call_limit, limit_model_calls
from retrivex.schemas.chunks import (
    ChunkDetail,
    ChunkEmbeddingInfo,
    ChunkOut,
    ChunkRunRequest,
    ChunkStatusOut,
    SimilarHitOut,
    SimilarOut,
    SimilarRequest,
)
from retrivex.schemas.common import Page
from retrivex.schemas.jobs import JobAccepted
from retrivex.services import chunking_service, embedding_service

router = APIRouter(tags=["chunks"], dependencies=[Depends(current_user)])


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


class _Paging:
    def __init__(
        self,
        page: Annotated[int, Query(ge=1)] = 1,
        per_page: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> None:
        self.page = page
        self.per_page = per_page


class _DocPaging(_Paging):
    def __init__(
        self,
        page: Annotated[int, Query(ge=1)] = 1,
        per_page: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> None:
        super().__init__(page, per_page)


def _out(chunk: Chunk, filename: str) -> dict[str, Any]:
    return {
        "id": chunk.id,
        "document_id": chunk.document_id,
        "project_id": chunk.project_id,
        "filename": filename,
        "text": chunk.text,
        "chunk_index": chunk.chunk_index,
        "token_count": chunk.token_count,
        "chunking_method": chunk.chunking_method,
        "chunk_size": chunk.chunk_size,
        "chunk_overlap": chunk.chunk_overlap,
        "start_char": chunk.start_char,
        "end_char": chunk.end_char,
        "metadata": chunk.chunk_metadata,
        "created_at": chunk.created_at,
    }


def known_embedding_model(model_id: str) -> int:
    """The dimension of a catalogue model; 400 for an id that is not in the catalogue."""
    spec = catalogue.find_spec(catalogue.MODEL_ALIASES.get(model_id, model_id))
    if spec is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"Unknown embedding model '{model_id}'",
            details={"resource": "embedding_model", "id": model_id},
        )
    return spec.dimensions


async def _page(
    session: AsyncSession, where: list[Any], order: list[Any], paging: _Paging
) -> Page[ChunkOut]:
    total = (
        await session.execute(
            select(func.count())
            .select_from(Chunk)
            .join(Document, Document.id == Chunk.document_id)
            .where(*where)
        )
    ).scalar_one()
    rows = (
        await session.execute(
            select(Chunk, Document.original_filename)
            .join(Document, Document.id == Chunk.document_id)
            .where(*where)
            .order_by(*order)
            .limit(paging.per_page)
            .offset((paging.page - 1) * paging.per_page)
        )
    ).all()
    return Page[ChunkOut](
        items=[ChunkOut.model_validate(_out(c, name)) for c, name in rows],
        total=total,
        page=paging.page,
        per_page=paging.per_page,
    )


@router.post(
    "/projects/{project_id}/chunk",
    response_model=JobAccepted,
    status_code=202,
    dependencies=[Depends(limit_model_calls)],
)
async def chunk_project(
    project_id: uuid.UUID,
    body: ChunkRunRequest,
    request: Request,
    user: CurrentUser,
    session: DbSession,
) -> JobAccepted:
    """Queue `project.chunk`: chunk every document (unchanged ones are skipped unless `force`),
    then embed what is missing. Progress and the per-file result are on the job."""
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    if body.embedding_model is not None:
        known_embedding_model(body.embedding_model)
    job_id = await chunking_service.enqueue_chunk_run(
        session,
        _settings(request),
        user,
        project,
        config=body.config,
        embedding_model=body.embedding_model,
        force=body.force,
    )
    return JobAccepted(job_id=job_id)


@router.get("/projects/{project_id}/chunk-status", response_model=ChunkStatusOut)
async def chunk_status(
    project_id: uuid.UUID,
    request: Request,
    user: CurrentUser,
    session: DbSession,
    embedding_model: Annotated[str | None, Query(max_length=100)] = None,
) -> ChunkStatusOut:
    """`is_complete` is true only when there are chunks and all of them are embedded."""
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    model_id = chunking_service.resolve_embedding_model(
        project, embedding_model, _settings(request)
    )
    known_embedding_model(model_id)
    total = await embedding_service.count_chunks(session, project.id)
    embedded = await embedding_service.count_embedded(session, project.id, model_id)
    return ChunkStatusOut(
        project_id=project.id,
        embedding_model=model_id,
        total_chunks=total,
        embedded_chunks=embedded,
        is_complete=total > 0 and embedded == total,
    )


@router.get("/projects/{project_id}/chunks", response_model=Page[ChunkOut])
async def list_project_chunks(
    project_id: uuid.UUID,
    user: CurrentUser,
    session: DbSession,
    paging: Annotated[_Paging, Depends()],
) -> Page[ChunkOut]:
    """Ordered by original filename, then `chunk_index`."""
    await owned_or_404(session, Project, project_id, user, resource="project")
    return await _page(
        session,
        [Chunk.project_id == project_id],
        [Document.original_filename, Chunk.document_id, Chunk.chunk_index],
        paging,
    )


@router.get("/documents/{document_id}/chunks", response_model=Page[ChunkOut])
async def list_document_chunks(
    document_id: uuid.UUID,
    user: CurrentUser,
    session: DbSession,
    paging: Annotated[_DocPaging, Depends()],
) -> Page[ChunkOut]:
    await owned_or_404(session, Document, document_id, user, resource="document")
    return await _page(session, [Chunk.document_id == document_id], [Chunk.chunk_index], paging)


@router.get("/chunks/{chunk_id}", response_model=ChunkDetail)
async def get_chunk(chunk_id: uuid.UUID, user: CurrentUser, session: DbSession) -> ChunkDetail:
    row = (
        await session.execute(
            select(Chunk, Document.original_filename)
            .join(Project, Project.id == Chunk.project_id)
            .join(Document, Document.id == Chunk.document_id)
            .where(Chunk.id == chunk_id, Project.owner_id == user.id)
        )
    ).first()
    if row is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "Chunk not found",
            details={"resource": "chunk", "id": str(chunk_id)},
        )
    chunk, filename = row
    infos = (
        await session.execute(
            select(ChunkEmbedding.model_id, ChunkEmbedding.dim, ChunkEmbedding.provider)
            .where(ChunkEmbedding.chunk_id == chunk_id)
            .order_by(ChunkEmbedding.model_id)
        )
    ).all()
    return ChunkDetail.model_validate(
        {
            **_out(chunk, filename),
            "embed_text": chunk.embed_text,
            "config_hash": chunk.config_hash,
            "embeddings": [ChunkEmbeddingInfo(model_id=m, dim=d, provider=p) for m, d, p in infos],
        }
    )


@router.post("/projects/{project_id}/chunks/similar", response_model=SimilarOut)
async def similar_chunks(
    project_id: uuid.UUID,
    body: SimilarRequest,
    request: Request,
    user: CurrentUser,
    session: DbSession,
) -> SimilarOut:
    """Nearest stored chunks by cosine similarity (best first) for a text or a raw vector.

    A vector whose length differs from the model's dimension is 422. A text query embeds the text
    with the model, so it counts against the model-call limit; a vector query does not.
    """
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    model_id = chunking_service.resolve_embedding_model(
        project, body.embedding_model, _settings(request)
    )
    dim = known_embedding_model(model_id)
    provider: str | None = None
    if body.vector is not None:
        vector = body.vector
        if len(vector) != dim:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Vector has {len(vector)} values; model '{model_id}' has {dim} dimensions",
                details={"expected": dim, "received": len(vector), "model": model_id},
            )
    else:
        assert body.text is not None
        check_model_call_limit(request, user)
        check_embedding_model(_settings(request), model_id)
        embedder = get_embedder(model_id, _settings(request))
        await session.commit()  # no connection is held while the model is waited for
        vector = await embedder.embed_query(body.text)
        provider = embedder.provider
    if body.document_id is not None:
        document = await owned_or_404(
            session, Document, body.document_id, user, resource="document"
        )
        if document.project_id != project.id:
            raise AppError(
                ErrorCode.NOT_FOUND,
                "Document not found",
                details={"resource": "document", "id": str(body.document_id)},
            )
    hits, index = await embedding_service.search_similar(
        session,
        project.id,
        model_id=model_id,
        dim=dim,
        vector=vector,
        limit=body.limit,
        document_id=body.document_id,
    )
    by_id: dict[uuid.UUID, tuple[Chunk, str]] = {}
    if hits:
        rows = (
            await session.execute(
                select(Chunk, Document.original_filename)
                .join(Document, Document.id == Chunk.document_id)
                .where(Chunk.id.in_([h.chunk_id for h in hits]))
            )
        ).all()
        by_id = {c.id: (c, name) for c, name in rows}
    items = [
        SimilarHitOut.model_validate({**_out(*by_id[h.chunk_id]), "score": h.score}) for h in hits
    ]
    return SimilarOut(
        embedding_model=model_id,
        provider=provider,
        dim=dim,
        index=index,
        items=items,
    )
