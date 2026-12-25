"""The background jobs of one project (X-JOB-01): at most one active job of a paid kind, and
none left running once the project is deleted."""

import uuid

from sqlalchemy import ColumnElement, String, cast, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.db.models.document import Document
from retrivex.db.models.evaluation import Evaluation
from retrivex.db.models.job import Job
from retrivex.db.models.project import Project
from retrivex.errors import AppError, ErrorCode
from retrivex.jobs import queue


async def refuse_second_job(
    session: AsyncSession, project_id: uuid.UUID, kind: str, message: str
) -> None:
    """409 while a job of `kind` for the project is queued or running. The project's row stays
    locked until the caller commits the new job, so two requests cannot both pass."""
    await session.execute(
        select(Project.id).where(Project.id == project_id).with_for_update(key_share=True)
    )
    active = await queue.active_job_id(session, kind, "project_id", str(project_id))
    if active is not None:
        raise AppError(
            ErrorCode.ALREADY_EXISTS, message, details={"resource": "job", "id": str(active)}
        )


def of_project(project_id: uuid.UUID) -> ColumnElement[bool]:
    """Jobs of the project: a job names its project, one of its documents or one of its runs."""
    documents = select(cast(Document.id, String)).where(Document.project_id == project_id)
    runs = select(Evaluation.job_id).where(Evaluation.project_id == project_id)
    return or_(
        Job.payload["project_id"].astext == str(project_id),
        Job.payload["document_id"].astext.in_(documents),
        Job.id.in_(runs),
    )


async def cancel_project_jobs(session: AsyncSession, project_id: uuid.UUID) -> None:
    """Cancel every queued or running job of the project, so that no paid work goes on for it.
    Each cancel commits."""
    jobs = (
        await session.execute(
            select(Job).where(Job.status.in_(queue.ACTIVE_STATUSES), of_project(project_id))
        )
    ).scalars()
    for job in jobs.all():
        await queue.cancel(session, job)
