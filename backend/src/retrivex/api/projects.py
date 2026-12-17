"""Project CRUD under /api/v1/projects (F-PRJ-01). Every project belongs to its owner."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from retrivex.auth.deps import CurrentUser, DbSession, current_user, owned_or_404
from retrivex.db.models.project import PROJECT_STATUSES, Project
from retrivex.errors import AppError, ErrorCode
from retrivex.schemas.common import MessageOut, Page
from retrivex.schemas.projects import ProjectCreate, ProjectDetail, ProjectOut, ProjectUpdate

router = APIRouter(prefix="/projects", tags=["projects"], dependencies=[Depends(current_user)])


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
    project = Project(owner_id=user.id, name=body.name, description=body.description)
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


@router.get("/{project_id}", response_model=ProjectDetail)
async def get_project(
    project_id: uuid.UUID, user: CurrentUser, session: DbSession
) -> ProjectDetail:
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    return ProjectDetail.model_validate(project)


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
    project_id: uuid.UUID, user: CurrentUser, session: DbSession
) -> MessageOut:
    """Delete the project and, by cascade, its rows. Stored files are cleaned up in P05."""
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    await session.delete(project)
    await session.commit()
    return MessageOut(message="Project deleted")
