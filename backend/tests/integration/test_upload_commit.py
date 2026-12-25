"""An upload whose commit is interrupted or fails keeps the files of the rows that are stored,
and only those.

covers: F-DOC-01
"""

import asyncio
import io
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from retrivex.config import Settings
from retrivex.db.models.document import Document
from retrivex.db.models.user import User
from retrivex.main import create_app
from retrivex.services import ingestion


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return Settings(database_url=database_url, environment="test", upload_dir=str(tmp_path))


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


class Reader:
    def __init__(self, data: bytes) -> None:
        self.data = io.BytesIO(data)

    async def read(self, size: int = -1, /) -> bytes:
        return self.data.read(size)


Commit = Callable[[Callable[[], Awaitable[None]]], Awaitable[None]]


async def upload(app: FastAPI, settings: Settings, owner: str, commit: Commit) -> None:
    """One upload whose storing transaction is committed by `commit(real_commit)`."""
    async with app.state.sessionmaker() as session:
        user = await session.get_one(User, uuid.UUID(owner))
        real, admit = session.commit, ingestion._Staging.admit

        async def admitting(staging: Any, admitted_in: Any) -> Any:
            session.commit = lambda: commit(real)  # type: ignore[method-assign]
            return await admit(staging, admitted_in)

        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(ingestion._Staging, "admit", admitting)
            await ingestion.upload_one(
                session,
                settings,
                user,
                project_id=None,
                filename="a.txt",
                reader=Reader(b"some text"),
            )


def files_in(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


async def stored(app: FastAPI, root: Path) -> tuple[list[str], list[str]]:
    """(the file keys of the rows, the files on disk)."""
    async with app.state.sessionmaker() as session:
        rows = list((await session.execute(select(Document.file_path))).scalars())
    return sorted(rows), files_in(root)


async def test_a_cancel_while_the_commit_runs_keeps_the_stored_files(
    client: Any, signup: Any, user_id_of: Any, app: FastAPI, settings: Settings, tmp_path: Path
) -> None:
    owner = await user_id_of(await signup())
    committed = asyncio.Event()

    async def slow(real: Callable[[], Awaitable[None]]) -> None:
        await real()  # the database has it; the answer is still on its way
        committed.set()
        await asyncio.sleep(0.3)

    task = asyncio.create_task(upload(app, settings, owner, slow))
    await asyncio.wait_for(committed.wait(), 20)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    rows, files = await stored(app, tmp_path)
    assert len(rows) == 1 and files == rows


@pytest.mark.parametrize("applied", [True, False])
async def test_a_commit_that_fails_deletes_only_files_without_a_row(
    client: Any,
    signup: Any,
    user_id_of: Any,
    app: FastAPI,
    settings: Settings,
    tmp_path: Path,
    applied: bool,
) -> None:
    owner = await user_id_of(await signup())

    async def lost(real: Callable[[], Awaitable[None]]) -> None:
        if applied:
            await real()
        raise OSError("connection lost")

    with pytest.raises(OSError, match="connection lost"):
        await upload(app, settings, owner, lost)
    rows, files = await stored(app, tmp_path)
    assert len(rows) == (1 if applied else 0) and files == rows
