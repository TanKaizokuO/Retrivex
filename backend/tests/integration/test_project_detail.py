"""What the project page is told about the stored chunks, the unprocessed files and whether the
analysis is older than the documents (review F2).

covers: F-PRJ-01, F-CHK-02, F-ANL-05
"""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event, text

from retrivex.config import Settings
from retrivex.ingest.processing import JOB_KIND as PROCESS_KIND
from retrivex.ingest.processing import process_document
from retrivex.jobs.worker import Worker
from retrivex.main import create_app
from retrivex.services import chunking_service

P = "/api/v1/projects"
D = "/api/v1/documents"
SMALL = {"method": "recursive", "chunk_size": 200, "overlap": 20}
BODY = "A telescope gathers light from distant galaxies. Planets follow elliptical orbits. " * 12


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return Settings(
        database_url=database_url,
        environment="test",
        upload_dir=str(tmp_path / "uploads"),
        job_backoff_base_seconds=0,
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def worker(app: FastAPI, settings: Settings) -> Worker:
    return Worker(
        app.state.sessionmaker,
        settings,
        handlers={
            PROCESS_KIND: process_document,
            chunking_service.JOB_KIND: chunking_service.run_project_chunking,
        },
    )


@pytest.fixture
async def headers(signup) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return await signup()


@pytest.fixture
async def project(client: httpx.AsyncClient, headers: dict[str, str]) -> str:
    return str((await client.post(P, json={"name": "detail"}, headers=headers)).json()["id"])


async def add(
    client: httpx.AsyncClient, headers: dict[str, str], pid: str, name: str, body: str = BODY
) -> str:
    response = await client.post(
        f"{P}/{pid}/documents",
        files={"file": (name, f"{name}. {body}".encode())},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def detail(client: httpx.AsyncClient, headers: dict[str, str], pid: str) -> dict[str, Any]:
    response = await client.get(f"{P}/{pid}", headers=headers)
    assert response.status_code == 200, response.text
    return dict(response.json())


async def chunk(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    pid: str,
    config: dict[str, Any],
    worker: Worker | None,
) -> None:
    response = await client.post(f"{P}/{pid}/chunk", json={"config": config}, headers=headers)
    assert response.status_code == 202, response.text
    if worker is not None:
        await worker.run_until_idle()


async def analyze(client: httpx.AsyncClient, headers: dict[str, str], pid: str) -> None:
    response = await client.post(f"{P}/{pid}/analyze", headers=headers)
    assert response.status_code == 200, response.text


async def sql(app: FastAPI, statement: str, **values: object) -> None:
    async with app.state.sessionmaker() as session:
        await session.execute(text(statement), values)
        await session.commit()


@contextmanager
def statements(app: FastAPI) -> Iterator[list[str]]:
    seen: list[str] = []

    def record(*args: Any) -> None:
        seen.append(str(args[2]))

    engine = app.state.engine.sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


async def test_chunk_settings_come_from_the_stored_chunks(
    app: FastAPI,
    client: httpx.AsyncClient,
    headers: dict[str, str],
    project: str,
    worker: Worker,
) -> None:
    ids = [await add(client, headers, project, name) for name in ("a.txt", "b.txt", "c.txt")]
    await worker.run_until_idle()
    assert (await detail(client, headers, project))["chunk_settings"] == []

    await chunk(client, headers, project, SMALL, worker)
    body = await detail(client, headers, project)
    [group] = body["chunk_settings"]
    assert group == {
        "method": "recursive",
        "base_method": None,
        "chunk_size": 200,
        "overlap": 20,
        "files": 3,
        "chunks": body["total_chunks"],
        "fully_recorded": True,
    }

    # A run that has only been asked for (queued, later cancelled) saves its settings, not chunks.
    await chunk(client, headers, project, {**SMALL, "chunk_size": 900}, None)
    body = await detail(client, headers, project)
    assert body["corpus_config"]["chunking"]["chunk_size"] == 900
    assert [g["chunk_size"] for g in body["chunk_settings"]] == [200]

    # After a partial run the rows differ: both are shown, the larger group first.
    await sql(app, "UPDATE chunks SET chunk_size = 900 WHERE document_id = :id", id=ids[0])
    groups = (await detail(client, headers, project))["chunk_settings"]
    assert [(g["chunk_size"], g["files"]) for g in groups] == [(200, 2), (900, 1)]


@pytest.mark.parametrize(
    ("config", "base_method", "fully_recorded"),
    [
        ({"method": "sentence_window", "window_size": 2}, None, False),
        ({"method": "contextual", "base_method": "sentence", "chunk_size": 300}, "sentence", False),
        ({"method": "paragraph", "chunk_size": 300}, None, True),
    ],
)
async def test_chunk_settings_say_when_the_rows_do_not_hold_everything(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    project: str,
    worker: Worker,
    config: dict[str, Any],
    base_method: str | None,
    fully_recorded: bool,
) -> None:
    await add(client, headers, project, "a.txt")
    await worker.run_until_idle()
    await chunk(client, headers, project, config, worker)
    [group] = (await detail(client, headers, project))["chunk_settings"]
    assert (group["method"], group["base_method"]) == (config["method"], base_method)
    assert group["fully_recorded"] is fully_recorded


async def test_unprocessed_files_counts_the_whole_project(
    app: FastAPI,
    client: httpx.AsyncClient,
    headers: dict[str, str],
    project: str,
    worker: Worker,
) -> None:
    ids = [await add(client, headers, project, name) for name in ("a.txt", "b.txt")]
    assert (await detail(client, headers, project))["unprocessed_files"] == 2
    await worker.run_until_idle()
    assert (await detail(client, headers, project))["unprocessed_files"] == 0
    await sql(app, "UPDATE documents SET status = 'processing' WHERE id = :id", id=ids[0])
    await sql(app, "UPDATE documents SET status = 'failed' WHERE id = :id", id=ids[1])
    assert (await detail(client, headers, project))["unprocessed_files"] == 1


async def test_analysis_is_compared_with_the_documents_it_read(
    app: FastAPI,
    client: httpx.AsyncClient,
    headers: dict[str, str],
    project: str,
    worker: Worker,
) -> None:
    async def changed() -> bool | None:
        value: bool | None = (await detail(client, headers, project))["analysis_documents_changed"]
        return value

    first = await add(client, headers, project, "a.txt")
    second = await add(client, headers, project, "b.txt")
    await worker.run_until_idle()
    assert await changed() is None  # nothing analysed

    await analyze(client, headers, project)
    assert await changed() is False

    # One file swapped for another: the count is the same.
    removed = await client.delete(f"{P}/{project}/files/{second}", headers=headers)
    assert removed.status_code == 200, removed.text
    await add(client, headers, project, "c.txt")
    await worker.run_until_idle()
    assert await changed() is True

    # Reprocessing that gives the same text is not a change.
    await analyze(client, headers, project)
    again = await client.post(f"{D}/{first}/reprocess", headers=headers)
    assert again.status_code in (200, 202), again.text
    assert await changed() is True  # pending: its text is not the one that was read
    await worker.run_until_idle()
    assert await changed() is False

    # The same file, another text.
    await sql(
        app,
        "UPDATE documents SET extracted_text = 'Other words.', updated_at = now() WHERE id = :id",
        id=first,
    )
    assert await changed() is True

    # An analysis stored by an earlier version says nothing about the documents.
    await sql(
        app,
        "UPDATE projects SET analysis_result = analysis_result - 'document_stamps' WHERE id = :id",
        id=project,
    )
    assert await changed() is None


async def test_detail_reads_no_text_and_does_not_query_per_file(
    app: FastAPI,
    client: httpx.AsyncClient,
    headers: dict[str, str],
    project: str,
    worker: Worker,
) -> None:
    async def read() -> list[str]:
        with statements(app) as seen:
            await detail(client, headers, project)
        return seen

    async def settle() -> None:
        await worker.run_until_idle()
        await chunk(client, headers, project, SMALL, worker)
        await analyze(client, headers, project)

    await add(client, headers, project, "a.txt")
    await settle()
    one = await read()
    for name in ("b.txt", "c.txt", "d.txt"):
        await add(client, headers, project, name)
    await settle()
    four = await read()

    assert len(four) == len(one)
    for statement in four:
        assert "extracted_text" not in statement.replace("md5(documents.extracted_text)", "")
        assert "chunks.text" not in statement
