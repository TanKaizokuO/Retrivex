"""Project CRUD under /api/v1/projects (F-PRJ-01). Every project belongs to its owner."""

import logging
import uuid
from typing import Annotated, Literal

import anyio
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select

from retrivex.auth.deps import CurrentUser, DbSession, current_user, owned_or_404
from retrivex.config import Settings
from retrivex.db.models.document import Document
from retrivex.db.models.project import PROJECT_STATUSES, Project
from retrivex.errors import AppError, ErrorCode
from retrivex.ingest import storage
from retrivex.ratelimit import limit_model_calls
from retrivex.schemas.common import MessageOut, Page
from retrivex.schemas.jobs import JobAccepted
from retrivex.schemas.projects import (
    ContentProfileOut,
    ProjectAnalysisOut,
    ProjectCreate,
    ProjectDetail,
    ProjectFileOut,
    ProjectOut,
    ProjectStatsOut,
    ProjectTemplateOut,
    ProjectUpdate,
    TemplateChunkingOut,
)
from retrivex.services import pipeline_service, project_jobs, project_state, validate
from retrivex.services.project_templates import TEMPLATES, chunking_for, corpus_config_for

router = APIRouter(prefix="/projects", tags=["projects"], dependencies=[Depends(current_user)])
logger = logging.getLogger(__name__)


def _stored[T: BaseModel](
    model: type[T], value: object, project_id: uuid.UUID
) -> tuple[T | None, bool]:
    """(JSON kept on a project as `model`, whether it no longer has that shape). JSON stored by an
    earlier version is left out of the answer instead of failing it."""
    if value is None:
        return None, False
    try:
        return model.model_validate(value), False
    except ValidationError:  # not logged: it quotes the stored values
        logger.warning("outdated analysis stored on project %s", project_id)
        return None, True


def _purge_files(
    upload_dir: str, owner_id: uuid.UUID, project_id: uuid.UUID, keys: list[str]
) -> None:
    for key in keys:
        storage.delete_file(upload_dir, key)
    storage.delete_project_dir(upload_dir, owner_id, project_id)


class _ListParams:
    def __init__(
        self,
        page: Annotated[int, Query(ge=1)] = 1,
        per_page: Annotated[int, Query(ge=1, le=100)] = 20,
        status: Literal["active", "archived"] | None = None,
    ) -> None:
        self.page = page
        self.per_page = per_page
        self.status = status


@router.post("", response_model=ProjectOut, status_code=201)
async def create_project(body: ProjectCreate, user: CurrentUser, session: DbSession) -> Project:
    project = Project(
        owner_id=user.id,
        name=body.name,
        description=body.description,
        corpus_config=corpus_config_for(body.template),
    )
    session.add(project)
    await session.commit()
    return project


@router.get("", response_model=Page[ProjectOut])
async def list_projects(
    user: CurrentUser, session: DbSession, params: Annotated[_ListParams, Depends()]
) -> Page[ProjectOut]:
    """The caller's projects, newest first by `updated_at`; `status` must be active|archived."""
    conditions = [Project.owner_id == user.id]
    if params.status is not None:
        conditions.append(Project.status == params.status)
    total = (
        await session.execute(select(func.count()).select_from(Project).where(*conditions))
    ).scalar_one()
    rows = (
        await session.execute(
            select(Project)
            .where(*conditions)
            .order_by(Project.updated_at.desc(), Project.id)
            .limit(params.per_page)
            .offset((params.page - 1) * params.per_page)
        )
    ).scalars()
    return Page[ProjectOut](
        items=[ProjectOut.model_validate(p) for p in rows],
        total=total,
        page=params.page,
        per_page=params.per_page,
    )


# The two fixed paths stand before `/{project_id}`, which would read them as an id.
@router.get("/templates", response_model=list[ProjectTemplateOut])
async def list_templates() -> list[ProjectTemplateOut]:
    """The templates a project can be created from, `blank` last."""
    listed = []
    for template in TEMPLATES:
        config = chunking_for(template)
        listed.append(
            ProjectTemplateOut(
                id=template.id,
                name=template.name,
                description=template.description,
                chunking=None
                if config is None
                else TemplateChunkingOut(
                    method=config.method, chunk_size=config.chunk_size, overlap=config.overlap
                ),
            )
        )
    return listed


@router.get("/stats", response_model=ProjectStatsOut)
async def project_stats(
    user: CurrentUser,
    session: DbSession,
    status: Literal["active", "archived"] = "active",
) -> ProjectStatsOut:
    """Totals over all the caller's projects of one status, counted by the database."""
    row = (
        await session.execute(
            select(
                func.count(),
                func.coalesce(func.sum(Project.total_files), 0),
                func.coalesce(func.sum(Project.total_chunks), 0),
                func.count(Project.dominant_doc_type.distinct()),
            ).where(Project.owner_id == user.id, Project.status == status)
        )
    ).one()
    return ProjectStatsOut(
        status=status, projects=row[0], files=row[1], chunks=row[2], document_types=row[3]
    )


@router.get("/{project_id}", response_model=ProjectDetail)
async def get_project(
    project_id: uuid.UUID, user: CurrentUser, session: DbSession
) -> ProjectDetail:
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    # Only the columns shown or compared: a document's text is large.
    documents = (
        await session.execute(
            select(
                *(getattr(Document, name) for name in ProjectFileOut.model_fields),
                Document.updated_at,
            )
            .where(Document.project_id == project.id)
            .order_by(Document.created_at.desc(), Document.id)
        )
    ).all()
    analysis, old_analysis = _stored(ProjectAnalysisOut, project.analysis_result, project.id)
    profile, old_profile = _stored(ContentProfileOut, project.content_profile, project.id)
    return ProjectDetail(
        **ProjectOut.model_validate(project).model_dump(),
        files=[ProjectFileOut.model_validate(d) for d in documents],
        corpus_config=project.corpus_config,
        analysis_result=analysis,
        content_profile=profile,
        analysis_outdated=old_analysis or old_profile,
        unprocessed_files=sum(d.status in project_state.UNPROCESSED for d in documents),
        chunk_settings=await project_state.chunk_settings(session, project.id),
        analysis_documents_changed=await project_state.documents_changed(
            session, documents, project.analysis_result
        ),
    )


@router.patch("/{project_id}", response_model=ProjectOut)
async def update_project(
    project_id: uuid.UUID, body: ProjectUpdate, user: CurrentUser, session: DbSession
) -> Project:
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    changes = body.model_dump(exclude_unset=True)
    if "name" in changes and changes["name"] is None:
        raise AppError(ErrorCode.BAD_REQUEST, "name cannot be null")
    if "status" in changes and changes["status"] not in PROJECT_STATUSES:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "status must be 'active' or 'archived'",
            details={"allowed": list(PROJECT_STATUSES)},
        )
    for field, value in changes.items():
        setattr(project, field, value)
    await session.commit()
    return project


@router.delete("/{project_id}", response_model=MessageOut)
async def delete_project(
    project_id: uuid.UUID, request: Request, user: CurrentUser, session: DbSession
) -> MessageOut:
    """Cancel the project's jobs, then delete it, its rows (by cascade) and every stored file of
    its documents."""
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    await project_jobs.cancel_project_jobs(session, project.id)
    keys = list(
        (
            await session.execute(
                select(Document.file_path).where(Document.project_id == project.id)
            )
        ).scalars()
    )
    await pipeline_service.forget_project_text(session, project.id)
    await session.delete(project)
    await session.commit()
    settings: Settings = request.app.state.settings
    await anyio.to_thread.run_sync(_purge_files, settings.upload_dir, user.id, project_id, keys)
    return MessageOut(message="Project deleted")


@router.post(
    "/{project_id}/validate",
    response_model=JobAccepted,
    status_code=202,
    dependencies=[Depends(limit_model_calls)],
)
async def validate_project(
    project_id: uuid.UUID, user: CurrentUser, session: DbSession
) -> JobAccepted:
    """Retrieval self-test as a job: questions cut from the project's own documents are run
    against it and graded A to D. A project with nothing to test gives `insufficient_data`."""
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    return JobAccepted(job_id=await validate.enqueue_validation(session, user, project))
