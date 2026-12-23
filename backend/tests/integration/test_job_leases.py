"""Lease tokens and documents that must reach a terminal state.

covers: X-JOB-01, F-DOC-08
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text

from hostile import slow_pdf
from retrivex.config import Settings
from retrivex.ingest import processing
from retrivex.ingest.extraction import Extraction
from retrivex.jobs import queue
from retrivex.jobs.worker import JobContext, Worker
from retrivex.main import create_app

P = "/api/v1/projects"
D = "/api/v1/documents"
J = "/api/v1/jobs"


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return Settings(
        database_url=database_url,
        environment="test",
        upload_dir=str(tmp_path / "uploads"),
        job_backoff_base_seconds=0,
        job_poll_interval_seconds=0.1,
        job_heartbeat_interval_seconds=60,  # a paused worker: it does not notice by itself
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


def make(app: FastAPI, settings: Settings, **handlers: Any) -> Worker:
    return Worker(
        app.state.sessionmaker,
        settings,
        handlers=handlers or {processing.JOB_KIND: processing.process_document},
    )


@pytest.fixture
def worker(app: FastAPI, settings: Settings) -> Worker:
    return make(app, settings)


@pytest.fixture
async def headers(signup) -> AsyncIterator[dict[str, str]]:  # type: ignore[no-untyped-def]
    yield await signup()


async def upload(client: httpx.AsyncClient, headers: dict[str, str], name: str, body: bytes) -> str:
    resp = await client.post(D, files={"file": (name, body)}, headers=headers)
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


async def document(client: httpx.AsyncClient, headers: dict[str, str], doc_id: str) -> Any:
    return (await client.get(f"{D}/{doc_id}", headers=headers)).json()


async def reprocess(
    client: httpx.AsyncClient, headers: dict[str, str], doc_id: str
) -> httpx.Response:
    return await client.post(f"{D}/{doc_id}/reprocess", headers=headers)


async def sql(app: FastAPI, statement: str, **params: Any) -> list[Any]:
    async with app.state.sessionmaker() as session:
        result = await session.execute(text(statement), params)
        rows = list(result) if result.returns_rows else []  # type: ignore[attr-defined]
        await session.commit()
        return rows


async def the_job(app: FastAPI) -> Any:
    (row,) = await sql(app, "SELECT * FROM jobs")
    return row


async def let_the_lease_go_stale(app: FastAPI) -> None:
    await sql(app, "UPDATE jobs SET heartbeat_at = now() - interval '2 minutes'")


async def until(condition: Any, seconds: float = 20) -> None:
    async with asyncio.timeout(seconds):
        while not await condition():  # noqa: ASYNC110 - waits on database state
            await asyncio.sleep(0.05)


async def test_cancelling_during_extraction_fails_the_document_and_stops_the_work(
    client: httpx.AsyncClient, headers: dict[str, str], app: FastAPI, worker: Worker
) -> None:
    doc = await upload(client, headers, "grid.pdf", slow_pdf(220))  # tens of seconds
    runner = asyncio.create_task(worker.run_until_idle())

    async def processing_started() -> bool:
        return (await document(client, headers, doc))["status"] == "processing"

    await until(processing_started)
    job = await the_job(app)
    assert (await client.post(f"{J}/{job.id}/cancel", headers=headers)).status_code == 200
    assert await asyncio.wait_for(runner, 10) == 1  # the extraction was killed, not awaited
    got = await document(client, headers, doc)
    assert (got["status"], got["error"]) == ("failed", "Processing was cancelled")
    assert (await reprocess(client, headers, doc)).status_code == 202


async def test_cancelling_a_queued_job_fails_the_document(
    client: httpx.AsyncClient, headers: dict[str, str], app: FastAPI
) -> None:
    doc = await upload(client, headers, "a.txt", b"hello")
    job = await the_job(app)
    assert (await client.post(f"{J}/{job.id}/cancel", headers=headers)).status_code == 200
    assert (await document(client, headers, doc))["status"] == "failed"
    assert (await reprocess(client, headers, doc)).status_code == 202


async def test_a_job_out_of_attempts_after_crashes_fails_the_document(
    client: httpx.AsyncClient, headers: dict[str, str], app: FastAPI, worker: Worker
) -> None:
    doc = await upload(client, headers, "a.txt", b"hello")
    await sql(app, "UPDATE jobs SET max_attempts = 1")
    async with app.state.sessionmaker() as session:
        assert await queue.claim(session, "dead-claim") is not None
    await sql(app, "UPDATE documents SET status = 'processing'")  # where the crash left it
    await let_the_lease_go_stale(app)
    assert await worker.requeue_stale() == 0
    got = await document(client, headers, doc)
    assert got["status"] == "failed" and "stopped responding" in got["error"]
    assert (await reprocess(client, headers, doc)).status_code == 202


async def test_a_failing_final_save_fails_the_document_without_leaking_text(
    client: httpx.AsyncClient, headers: dict[str, str], app: FastAPI, worker: Worker
) -> None:
    await sql(
        app,
        "CREATE FUNCTION refuse_ready() RETURNS trigger LANGUAGE plpgsql AS "
        "$$ BEGIN RAISE EXCEPTION 'no room'; END $$",
    )
    try:
        await sql(
            app,
            "CREATE TRIGGER refuse_ready BEFORE UPDATE ON documents FOR EACH ROW "
            "WHEN (NEW.status = 'ready') EXECUTE FUNCTION refuse_ready()",
        )
        doc = await upload(client, headers, "a.txt", b"SECRET-CONTENT")
        assert await worker.run_until_idle() == 3
        got = await document(client, headers, doc)
        assert (got["status"], got["error"]) == ("failed", "The extracted text could not be saved")
        job = await the_job(app)
        assert job.status == "failed" and "SECRET-CONTENT" not in job.error
    finally:
        await sql(app, "DROP FUNCTION refuse_ready() CASCADE")
    assert (await reprocess(client, headers, doc)).status_code == 202


async def test_text_that_cannot_be_stored_is_sanitised(
    client: httpx.AsyncClient, headers: dict[str, str], worker: Worker
) -> None:
    doc = await upload(client, headers, "s.json", b'{"a": "x\\ud800y"}')
    assert await worker.run_until_idle() == 1
    got = await document(client, headers, doc)
    assert got["status"] == "ready", got["error"]
    assert "x\ufffdy" in got["extracted_text"]


async def test_reprocess_is_refused_only_while_a_job_is_active(
    client: httpx.AsyncClient, headers: dict[str, str], app: FastAPI
) -> None:
    doc = await upload(client, headers, "a.txt", b"hello")
    queued = await reprocess(client, headers, doc)
    assert queued.status_code == 409  # its job has not run yet: a second would run it twice
    await sql(app, "DELETE FROM jobs")
    await sql(app, "UPDATE documents SET status = 'processing'")  # stranded by older code
    assert (await reprocess(client, headers, doc)).status_code == 202
    assert (await reprocess(client, headers, doc)).status_code == 409


async def test_a_claim_that_lost_its_lease_cannot_finish_the_job_of_its_sibling(
    client: httpx.AsyncClient, headers: dict[str, str], app: FastAPI, settings: Settings
) -> None:
    releases = [asyncio.Event(), asyncio.Event()]
    claims: list[JobContext] = []

    async def handler(ctx: JobContext) -> dict[str, Any]:
        number = len(claims)
        claims.append(ctx)
        await releases[number].wait()
        return {"claim": number}

    worker = make(app, settings, wait=handler)  # one worker id, like its concurrent loops
    owner = (await client.get("/api/v1/auth/me", headers=headers)).json()["id"]
    async with app.state.sessionmaker() as session:
        await queue.enqueue(session, owner_id=uuid.UUID(owner), kind="wait")

    async def started(count: int) -> None:
        async def reached() -> bool:
            return len(claims) == count

        await until(reached)

    first = asyncio.create_task(worker.run_one())
    await started(1)
    await let_the_lease_go_stale(app)
    assert await worker.requeue_stale() == 1
    second = asyncio.create_task(worker.run_one())
    await started(2)

    releases[0].set()
    await asyncio.wait_for(first, 10)
    job = await the_job(app)
    assert (job.status, job.result) == ("running", None)
    assert await claims[0].is_cancelled() and not await claims[1].is_cancelled()
    releases[1].set()
    await asyncio.wait_for(second, 10)
    job = await the_job(app)
    assert (job.status, job.result) == ("completed", {"claim": 1})


async def test_a_stale_claim_cannot_overwrite_the_document(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    app: FastAPI,
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = asyncio.Event()
    calls: list[int] = []

    async def extract(*args: Any, **kwargs: Any) -> Extraction:
        calls.append(len(calls))
        if len(calls) == 1:
            await release.wait()
            return Extraction(text="from the stale claim")
        return Extraction(text="from the current claim")

    monkeypatch.setattr(processing, "extract_isolated", extract)
    doc = await upload(client, headers, "a.txt", b"hello")
    stale = asyncio.create_task(worker.run_one())

    async def blocked() -> bool:
        return len(calls) == 1

    await until(blocked)
    await let_the_lease_go_stale(app)
    assert await worker.requeue_stale() == 1
    assert await worker.run_one() is True
    release.set()
    await asyncio.wait_for(stale, 10)
    assert (await document(client, headers, doc))["extracted_text"] == "from the current claim"


async def test_a_handler_whose_lease_is_lost_is_aborted(
    client: httpx.AsyncClient, headers: dict[str, str], app: FastAPI, settings: Settings
) -> None:
    started, aborted = asyncio.Event(), asyncio.Event()

    async def stuck(ctx: JobContext) -> None:
        started.set()
        try:
            await asyncio.sleep(60)  # no cancel checkpoint
        finally:
            aborted.set()

    quick = settings.model_copy(update={"job_heartbeat_interval_seconds": 0.1})
    worker = make(app, quick, stuck=stuck)
    owner = (await client.get("/api/v1/auth/me", headers=headers)).json()["id"]
    async with app.state.sessionmaker() as session:
        await queue.enqueue(session, owner_id=uuid.UUID(owner), kind="stuck")
    runner = asyncio.create_task(worker.run_one())
    await asyncio.wait_for(started.wait(), 10)
    await sql(app, "UPDATE jobs SET locked_by = 'another-claim'")
    assert await asyncio.wait_for(runner, 10) is True
    assert aborted.is_set()
    job = await the_job(app)
    assert (job.status, job.locked_by) == ("running", "another-claim")


async def test_stopping_the_worker_still_cancels_a_running_handler(
    client: httpx.AsyncClient, headers: dict[str, str], app: FastAPI, settings: Settings
) -> None:
    started = asyncio.Event()

    async def stuck(ctx: JobContext) -> None:
        started.set()
        await asyncio.sleep(60)

    worker = make(app, settings, stuck=stuck)
    owner = (await client.get("/api/v1/auth/me", headers=headers)).json()["id"]
    async with app.state.sessionmaker() as session:
        await queue.enqueue(session, owner_id=uuid.UUID(owner), kind="stuck")
    runner = asyncio.create_task(worker.run_one())
    await asyncio.wait_for(started.wait(), 10)
    runner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(runner, 10)
