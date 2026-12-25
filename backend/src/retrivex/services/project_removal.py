"""Deleting a project with everything that hangs on it (F-PRJ-01)."""

import anyio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.config import Settings
from retrivex.db.models.document import Document
from retrivex.db.models.project import Project
from retrivex.ingest import storage
from retrivex.services import pipeline_service, project_jobs


async def delete_project(session: AsyncSession, settings: Settings, project: Project) -> None:
    """Cancel the project's jobs, then delete it, its rows (by cascade) and every stored file of
    its documents. Commits."""
    owner_id, project_id = project.owner_id, project.id
    await project_jobs.cancel_project_jobs(session, project_id)
    # Documents before the project row (`services.quota`), so that the cascade cannot deadlock
    # with a transaction that is writing one of them.
    keys = list(
        (
            await session.execute(
                select(Document.file_path)
                .where(Document.project_id == project_id)
                .order_by(Document.id)
                .with_for_update()
            )
        ).scalars()
    )
    await pipeline_service.forget_project_text(session, project_id)
    await session.delete(project)
    await session.commit()

    def purge() -> None:
        for key in keys:
            storage.delete_file(settings.upload_dir, key)
        storage.delete_project_dir(settings.upload_dir, owner_id, project_id)

    await anyio.to_thread.run_sync(purge)
