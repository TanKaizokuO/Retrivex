"""Document upload, listing, download and deletion (F-DOC-01/02/03/09/10, F-PRJ-02)."""

import logging
import uuid
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.auth.deps import CurrentUser, DbSession, current_user, owned_or_404
from retrivex.config import Settings
from retrivex.db.models.document import Document
from retrivex.db.models.project import Project
from retrivex.db.models.user import User
from retrivex.errors import AppError, ErrorCode
from retrivex.ingest import storage
from retrivex.ingest.validation import (
    DOCUMENT_TYPES,
    UploadRejected,
    UploadValidator,
    check_not_legacy_doc,
    detect_file_type,
    sanitize_filename,
)
from retrivex.schemas.common import MessageOut, Page
from retrivex.schemas.documents import DocumentDetail, DocumentOut
from retrivex.services import project_stats

logger = logging.getLogger(__name__)

router = APIRouter(tags=["documents"], dependencies=[Depends(current_user)])

PDF_MEDIA_TYPE = "application/pdf"
DEFAULT_MEDIA_TYPE = "application/octet-stream"


class _ListParams:
    def __init__(
        self,
        page: Annotated[int, Query(ge=1)] = 1,
        per_page: Annotated[int, Query(ge=1, le=100)] = 20,
        file_type: str | None = None,
    ) -> None:
        self.page = page
        self.per_page = per_page
        self.file_type = file_type


def _rejection(exc: UploadRejected) -> AppError:
    return AppError(
        ErrorCode.BAD_REQUEST,
        exc.message,
        status_code=exc.status_code,
        details={"reason": exc.reason},
    )


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


async def _store_upload(
    request: Request,
    session: AsyncSession,
    user: User,
    upload: UploadFile,
    project: Project | None,
) -> Document:
    """Validate, store and record one uploaded file (status `pending`). Commits."""
    settings = _settings(request)
    original = sanitize_filename(upload.filename)
    if original is None:
        raise AppError(ErrorCode.BAD_REQUEST, "Filename is required")
    file_type = detect_file_type(original)
    try:
        check_not_legacy_doc(file_type)
        stored = await storage.store_stream(
            settings.upload_dir,
            owner_id=user.id,
            project_id=project.id if project is not None else None,
            original_filename=original,
            reader=upload,
            validator=UploadValidator(file_type, settings.max_upload_size_mb * 1024 * 1024),
        )
    except UploadRejected as exc:
        raise _rejection(exc) from exc
    document = Document(
        owner_id=user.id,
        project_id=project.id if project is not None else None,
        filename=stored.stored_name,
        original_filename=original,
        file_path=stored.key,
        file_type=file_type,
        file_size_bytes=stored.size,
        sha256=stored.sha256,
        status="pending",
        is_processed=False,
    )
    session.add(document)
    try:
        await session.flush()
        if project is not None:
            await project_stats.recompute(session, project.id)
        await session.commit()
    except BaseException:
        await session.rollback()
        storage.delete_file(settings.upload_dir, stored.key)
        raise
    logger.info(
        "document uploaded",
        extra={"document_id": str(document.id), "file_type": file_type, "size": stored.size},
    )
    return document


async def _to_out(session: AsyncSession, document: Document) -> DocumentOut:
    counts = await project_stats.chunk_counts(session, [document.id])
    return DocumentOut.model_validate(document).model_copy(
        update={"chunk_count": counts.get(document.id, 0)}
    )


async def _list(
    session: AsyncSession, user: User, params: _ListParams, project_id: uuid.UUID | None
) -> Page[DocumentOut]:
    conditions = [Document.owner_id == user.id]
    if project_id is not None:
        conditions.append(Document.project_id == project_id)
    if params.file_type is not None:
        conditions.append(Document.file_type == params.file_type)
    total = (
        await session.execute(select(func.count()).select_from(Document).where(*conditions))
    ).scalar_one()
    rows = list(
        (
            await session.execute(
                select(Document)
                .where(*conditions)
                .order_by(Document.created_at.desc(), Document.id)
                .limit(params.per_page)
                .offset((params.page - 1) * params.per_page)
            )
        ).scalars()
    )
    counts = await project_stats.chunk_counts(session, [d.id for d in rows])
    items = [
        DocumentOut.model_validate(d).model_copy(update={"chunk_count": counts.get(d.id, 0)})
        for d in rows
    ]
    return Page[DocumentOut](items=items, total=total, page=params.page, per_page=params.per_page)


async def _remove(request: Request, session: AsyncSession, document: Document) -> None:
    """Delete the row (chunks cascade), recompute the project, then unlink the stored file."""
    key, project_id = document.file_path, document.project_id
    await session.delete(document)
    if project_id is not None:
        await project_stats.recompute(session, project_id)
    await session.commit()
    await anyio.to_thread.run_sync(storage.delete_file, _settings(request).upload_dir, key)


@router.post("/projects/{project_id}/documents", response_model=DocumentOut, status_code=201)
async def upload_project_document(
    project_id: uuid.UUID,
    request: Request,
    user: CurrentUser,
    session: DbSession,
    file: Annotated[UploadFile, File()],
) -> DocumentOut:
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    document = await _store_upload(request, session, user, file, project)
    return await _to_out(session, document)


@router.post("/documents", response_model=DocumentOut, status_code=201)
async def upload_document(
    request: Request,
    user: CurrentUser,
    session: DbSession,
    file: Annotated[UploadFile, File()],
    project_id: uuid.UUID | None = None,
) -> DocumentOut:
    """Standalone upload (project null) or, with `project_id`, into that project."""
    project = (
        await owned_or_404(session, Project, project_id, user, resource="project")
        if project_id is not None
        else None
    )
    document = await _store_upload(request, session, user, file, project)
    return await _to_out(session, document)


@router.get("/projects/{project_id}/documents", response_model=Page[DocumentOut])
async def list_project_documents(
    project_id: uuid.UUID,
    user: CurrentUser,
    session: DbSession,
    params: Annotated[_ListParams, Depends()],
) -> Page[DocumentOut]:
    await owned_or_404(session, Project, project_id, user, resource="project")
    return await _list(session, user, params, project_id)


@router.get("/documents", response_model=Page[DocumentOut])
async def list_documents(
    user: CurrentUser, session: DbSession, params: Annotated[_ListParams, Depends()]
) -> Page[DocumentOut]:
    """The caller's documents (all projects and standalone), newest first."""
    return await _list(session, user, params, None)


@router.get("/documents/{document_id}", response_model=DocumentDetail)
async def get_document(
    document_id: uuid.UUID, user: CurrentUser, session: DbSession
) -> DocumentDetail:
    document = await owned_or_404(session, Document, document_id, user, resource="document")
    out = await _to_out(session, document)
    return DocumentDetail(**out.model_dump(), extracted_text=document.extracted_text)


@router.get("/documents/{document_id}/content")
async def get_document_content(
    document_id: uuid.UUID, request: Request, user: CurrentUser, session: DbSession
) -> FileResponse:
    """The original bytes as an attachment. Only PDFs get a specific content type."""
    document = await owned_or_404(session, Document, document_id, user, resource="document")
    try:
        path = storage.resolve(_settings(request).upload_dir, document.file_path)
    except ValueError:
        path = None
    if path is None or not await anyio.Path(path).is_file():
        logger.error("stored file is missing", extra={"document_id": str(document.id)})
        raise AppError(
            ErrorCode.NOT_FOUND,
            "The stored file for this document is missing",
            details={"resource": "document_file", "id": str(document.id)},
        )
    media_type = PDF_MEDIA_TYPE if document.file_type == "pdf" else DEFAULT_MEDIA_TYPE
    return FileResponse(
        path,
        media_type=media_type,
        filename=document.original_filename,
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.delete("/documents/{document_id}", response_model=MessageOut)
async def delete_document(
    document_id: uuid.UUID, request: Request, user: CurrentUser, session: DbSession
) -> MessageOut:
    document = await owned_or_404(session, Document, document_id, user, resource="document")
    await _remove(request, session, document)
    return MessageOut(message="Document deleted")


@router.delete("/projects/{project_id}/files/{file_id}", response_model=MessageOut)
async def remove_project_file(
    project_id: uuid.UUID,
    file_id: uuid.UUID,
    request: Request,
    user: CurrentUser,
    session: DbSession,
) -> MessageOut:
    """F-PRJ-02: remove a document from its project (deletes it and its stored file)."""
    await owned_or_404(session, Project, project_id, user, resource="project")
    document = await owned_or_404(session, Document, file_id, user, resource="document")
    if document.project_id != project_id:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "Document not found",
            details={"resource": "document", "id": str(file_id)},
        )
    await _remove(request, session, document)
    return MessageOut(message="Document removed from project")


__all__ = ["DOCUMENT_TYPES", "router"]
