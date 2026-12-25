"""Deleting a project takes its documents before the project, as every other writer does.

covers: F-PRJ-01
"""

import asyncio
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete, select, text

from retrivex.config import Settings
from retrivex.db.models.document import Document
from retrivex.db.models.job import Job
from retrivex.db.models.project import Project
from retrivex.main import create_app

P = "/api/v1/projects"


@pytest.fixture
def app(database_url: str, tmp_path: Path) -> FastAPI:
    return create_app(
        Settings(database_url=database_url, environment="test", upload_dir=str(tmp_path))
    )


async def waiting_for_a_lock(app: FastAPI) -> bool:
    async with app.state.sessionmaker() as session:
        blocked = await session.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND wait_event_type = 'Lock'"
            )
        )
    return bool(blocked)


async def test_a_delete_does_not_deadlock_with_a_writer_of_a_document(
    client: httpx.AsyncClient, signup: Any, app: FastAPI
) -> None:
    headers = await signup()
    pid = (await client.post(P, json={"name": "p"}, headers=headers)).json()["id"]
    sent = await client.post(
        f"{P}/{pid}/documents", files={"file": ("a.txt", b"some text")}, headers=headers
    )
    assert sent.status_code == 201, sent.text
    # No job left to cancel: its own update of the document would wait first.
    async with app.state.sessionmaker() as session:
        await session.execute(delete(Job))
        await session.commit()
    async with app.state.sessionmaker() as writer:
        # What processing does: the document's row, then the project's.
        await writer.execute(
            select(Document.id)
            .where(Document.project_id == uuid.UUID(pid))
            .with_for_update(key_share=True)
        )
        deleting = asyncio.create_task(client.delete(f"{P}/{pid}", headers=headers))
        async with asyncio.timeout(20):
            while not await waiting_for_a_lock(app):  # noqa: ASYNC110 the database says when
                await asyncio.sleep(0.02)
        await writer.execute(
            select(Project.id).where(Project.id == uuid.UUID(pid)).with_for_update(key_share=True)
        )
        await writer.commit()
    response = await asyncio.wait_for(deleting, 30)
    assert response.status_code == 200, response.text
    assert (await client.get(f"{P}/{pid}", headers=headers)).status_code == 404
