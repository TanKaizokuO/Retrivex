"""One job at a time may rewrite or rely on a project's chunk set (F-CHK-02, F-PIP-01).

A project has one set of chunks, so a chunk run or a pipeline run with another config would
replace the chunks under the one already going. Queueing any of them goes through here.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.db.models.job import Job
from retrivex.db.models.project import Project
from retrivex.errors import AppError, ErrorCode
from retrivex.jobs import queue

CHUNK_KIND = "project.chunk"
PIPELINE_RUN_KIND = "pipeline.run"
PIPELINE_EXECUTE_KIND = "pipeline.execute"
INDEX_KINDS = (CHUNK_KIND, PIPELINE_RUN_KIND, PIPELINE_EXECUTE_KIND)  # payload `project_id`


async def require_idle_index(session: AsyncSession, project_id: uuid.UUID) -> None:
    """409 `index_busy` while a chunk or pipeline job of the project is queued or running.

    The project row stays locked until the caller's transaction ends, so two requests cannot both
    pass. Take this lock before any other (a pipeline row, say). `FOR NO KEY UPDATE`, as
    `project_jobs.refuse_second_job`: rows that reference the project can still be written.
    """
    await session.execute(
        select(Project.id).where(Project.id == project_id).with_for_update(key_share=True)
    )
    active = (
        await session.execute(
            select(Job.id, Job.kind)
            .where(
                Job.kind.in_(INDEX_KINDS),
                Job.status.in_(queue.ACTIVE_STATUSES),
                Job.payload["project_id"].astext == str(project_id),
            )
            .limit(1)
        )
    ).first()
    if active is None:
        return
    what = "A chunking run" if active.kind == CHUNK_KIND else "A pipeline run"
    raise AppError(
        ErrorCode.ALREADY_EXISTS,
        f"{what} for this project is already queued or running",
        details={"reason": "index_busy", "resource": "job", "id": str(active.id)},
    )
