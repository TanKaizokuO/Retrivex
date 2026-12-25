"""A worker that is stopped puts what it runs back in the queue, and every such job can start
again.

covers: X-JOB-01
"""

import asyncio
import os
import signal
import sys
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, update

import evalkit
from evalkit import P
from retrivex.config import Settings
from retrivex.db.models.dataset import TestDataset
from retrivex.db.models.evaluation import Evaluation, EvaluationResult
from retrivex.db.models.job import Job
from retrivex.jobs import queue
from retrivex.jobs.worker import JobContext, Worker
from retrivex.main import create_app
from retrivex.services import evaluation_runs

SLOW = "test.slow"


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    made = evalkit.make_settings(database_url, tmp_path / "uploads")
    return made.model_copy(update={"job_poll_interval_seconds": 0.1})


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def worker(app: FastAPI, settings: Settings) -> Worker:
    return evalkit.make_worker(app, settings)


@pytest.fixture
async def env(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
) -> AsyncIterator[tuple[str, str, dict[str, str]]]:
    headers = await signup()
    pid = await evalkit.make_project(client, headers, worker)
    did = await evalkit.make_dataset(client, headers, pid)
    yield pid, did, headers


async def job_row(app: FastAPI, job_id: uuid.UUID | str) -> Job:
    async with app.state.sessionmaker() as session:
        return await session.get_one(Job, uuid.UUID(str(job_id)))


async def enqueue(app: FastAPI, owner: str, kind: str, max_attempts: int = 1) -> uuid.UUID:
    async with app.state.sessionmaker() as session:
        job = await queue.enqueue(
            session, owner_id=uuid.UUID(owner), kind=kind, max_attempts=max_attempts
        )
        return job.id


async def stop_while_running(
    app: FastAPI,
    settings: Settings,
    handlers: dict[str, Callable[[JobContext], Awaitable[dict[str, Any] | None]]],
    started: asyncio.Event,
) -> None:
    """Run a background worker until `started`, then stop it."""
    running = Worker(app.state.sessionmaker, settings, handlers=handlers)
    running.start(1)
    try:
        await asyncio.wait_for(started.wait(), 30)
    finally:
        await asyncio.wait_for(running.stop(), 30)


def assert_requeued(job: Job) -> None:
    assert (job.status, job.attempts, job.locked_by) == ("queued", 0, None), job.message


async def test_a_stopped_worker_requeues_its_job_without_counting_the_attempt(
    app: FastAPI,
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    user_id_of,  # type: ignore[no-untyped-def]
    settings: Settings,
) -> None:
    started = asyncio.Event()

    async def slow(ctx: JobContext) -> dict[str, Any] | None:
        started.set()
        await asyncio.sleep(60)
        return None

    async def quick(ctx: JobContext) -> dict[str, Any] | None:
        return {"attempt": ctx.attempt}

    owner = await user_id_of(await signup())
    job_id = await enqueue(app, owner, SLOW)
    await stop_while_running(app, settings, {SLOW: slow}, started)
    assert_requeued(await job_row(app, job_id))

    again = Worker(app.state.sessionmaker, settings, handlers={SLOW: quick})
    assert await again.run_until_idle() == 1
    job = await job_row(app, job_id)
    assert job.status == "completed" and job.result == {"attempt": 1}


async def test_sigterm_stops_the_worker_process_and_requeues(
    app: FastAPI,
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    user_id_of,  # type: ignore[no-untyped-def]
    database_url: str,
    tmp_path: Path,
) -> None:
    script = """
import asyncio
from retrivex.cli import app
from retrivex.jobs.worker import register

@register("test.slow")
async def slow(ctx):
    print("JOB STARTED", flush=True)
    await asyncio.sleep(60)

app(["worker"])
"""
    owner = await user_id_of(await signup())
    job_id = await enqueue(app, owner, SLOW)
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        script,
        cwd=tmp_path,
        env={
            **os.environ,
            "RETRIVEX_DATABASE_URL": database_url,
            "RETRIVEX_ENVIRONMENT": "test",
            "RETRIVEX_LLM_PROVIDER": "fake",
        },
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        assert process.stdout is not None
        async with asyncio.timeout(60):
            while b"JOB STARTED" not in (line := await process.stdout.readline()):
                assert line, "the worker ended before it took the job"
        process.send_signal(signal.SIGTERM)
        await asyncio.wait_for(process.communicate(), 30)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    assert process.returncode == 0
    assert_requeued(await job_row(app, job_id))


async def test_a_stopped_benchmark_runs_no_further_cell_and_starts_again(
    app: FastAPI,
    client: httpx.AsyncClient,
    env,  # type: ignore[no-untyped-def]
    worker: Worker,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, did, h = env
    created = await client.post(f"{P}/{pid}/benchmarks", json={"dataset_id": did}, headers=h)
    assert created.status_code == 202, created.text
    job_id = created.json()["job_id"]
    loop, started, ticks = asyncio.get_running_loop(), asyncio.Event(), []
    real = evaluation_runs.run_sweep

    async def slow_sweep(*args: Any, progress: Any, **kwargs: Any) -> Any:
        def slow(p: Any) -> None:
            progress(p)
            ticks.append(p.done)
            loop.call_soon_threadsafe(started.set)
            time.sleep(0.5)

        return await real(*args, progress=slow, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(evaluation_runs, "run_sweep", slow_sweep)
        await stop_while_running(
            app, settings, {evaluation_runs.BENCHMARK_KIND: evaluation_runs.run_benchmark}, started
        )
        assert_requeued(await job_row(app, job_id))
        at_stop = len(ticks)
        await asyncio.sleep(1.5)  # the sweep thread ends at its next cell
        assert len(ticks) == at_stop

    assert await worker.run_until_idle() == 1
    run = (await client.get(f"/api/v1/benchmarks/{created.json()['id']}", headers=h)).json()
    assert run["status"] == "completed" and run["summary"]["cells"] == 3, run


async def test_a_stopped_evaluation_starts_again_without_doubled_results(
    app: FastAPI,
    client: httpx.AsyncClient,
    env,  # type: ignore[no-untyped-def]
    worker: Worker,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, did, h = env
    created = await client.post(
        "/api/v1/evaluations",
        json={"project_id": pid, "dataset_id": did, "config": {"retrieval": {"method": "keyword"}}},
        headers=h,
    )
    assert created.status_code == 202, created.text
    run_id, job_id = uuid.UUID(created.json()["id"]), created.json()["job_id"]
    started, calls = asyncio.Event(), []
    real = evaluation_runs._run_item

    async def stall_on_the_third(*args: Any, **kwargs: Any) -> Any:
        calls.append(None)
        if len(calls) == 3:
            started.set()
            await asyncio.sleep(60)
        return await real(*args, **kwargs)

    async def stored() -> int:
        async with app.state.sessionmaker() as session:
            return await session.scalar(
                select(func.count())
                .select_from(EvaluationResult)
                .where(EvaluationResult.evaluation_id == run_id)
            )

    with monkeypatch.context() as patched:
        patched.setattr(evaluation_runs, "_run_item", stall_on_the_third)
        await stop_while_running(
            app,
            settings,
            {evaluation_runs.EVALUATION_KIND: evaluation_runs.run_evaluation},
            started,
        )
    assert_requeued(await job_row(app, job_id))
    assert await stored() == 2

    assert await worker.run_until_idle() == 1
    async with app.state.sessionmaker() as session:
        run = await session.get_one(Evaluation, run_id)
    assert run.status == "completed", run.error
    assert await stored() == run.total_queries == run.completed_queries


async def test_a_synthesis_run_twice_stores_one_dataset(
    app: FastAPI,
    client: httpx.AsyncClient,
    env,  # type: ignore[no-untyped-def]
    worker: Worker,
) -> None:
    """A worker stopped after the questions were stored, before the job was finished."""
    pid, _, h = env
    created = await client.post(f"{P}/{pid}/datasets/synthesize", json={"n": 3}, headers=h)
    assert created.status_code == 202, created.text
    job_id = uuid.UUID(created.json()["job_id"])
    assert await worker.run_until_idle() == 1
    first = (await job_row(app, job_id)).result
    async with app.state.sessionmaker() as session:
        await session.execute(
            update(Job).where(Job.id == job_id).values(status="queued", attempts=0, result=None)
        )
        await session.commit()

    assert await worker.run_until_idle() == 1
    job = await job_row(app, job_id)
    assert job.status == "completed", job.error
    assert job.result is not None and first is not None
    assert job.result["dataset_id"] == first["dataset_id"]
    assert job.result["count"] == first["count"]
    async with app.state.sessionmaker() as session:
        synthetic = await session.scalar(
            select(func.count()).select_from(TestDataset).where(TestDataset.source == "synthetic")
        )
    assert synthetic == 1
