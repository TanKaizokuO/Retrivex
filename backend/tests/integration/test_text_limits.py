"""Jobs that hold a project's text in the worker process refuse a project that is too large,
before loading any of it.

covers: X-BEN-03, F-EVL-09
"""

import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, literal, select, update

import evalkit
from evalkit import P
from retrivex.config import Settings
from retrivex.db.models.document import Document
from retrivex.jobs.worker import Worker
from retrivex.main import create_app
from retrivex.services import dataset_service, evaluation_runs

MB = 1024 * 1024
CHUNKER = {"method": "recursive", "chunk_size": 512, "overlap": 50}


def sweep(*chunkers: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": "mini",
        "chunkers": list(chunkers or (CHUNKER,)),
        "retrievers": ["keyword"],
        "rerankers": ["none"],
    }


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    made = evalkit.make_settings(database_url, tmp_path / "uploads")
    return made.model_copy(update={"analyze_max_text_mb": 1})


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


async def grow(app: FastAPI, pid: str, chars: int) -> None:
    """Give one document of the project `chars` characters of text."""
    async with app.state.sessionmaker() as session:
        first = (
            select(Document.id)
            .where(Document.project_id == uuid.UUID(pid))
            .order_by(Document.original_filename)
            .limit(1)
        )
        await session.execute(
            update(Document)
            .where(Document.id == first.scalar_subquery())
            .values(extracted_text=func.repeat(literal("word "), chars // 5))
        )
        await session.commit()


def refuse_loading(monkeypatch: pytest.MonkeyPatch) -> None:
    async def loaded(*args: object, **kwargs: object) -> None:
        raise AssertionError("the project's text was loaded")

    monkeypatch.setattr(evaluation_runs, "_corpus_docs", loaded)
    monkeypatch.setattr(evaluation_runs, "project_corpus", loaded)
    monkeypatch.setattr(dataset_service, "project_corpus", loaded)
    monkeypatch.setattr(dataset_service, "project_texts", loaded)


def assert_too_large(response: httpx.Response) -> str:
    assert response.status_code == 400, response.text
    error = response.json()["error"]
    assert error["details"]["reason"] == "too_much_text", error
    return str(error["message"])


async def job_error(
    client: httpx.AsyncClient, headers: dict[str, str], job_id: str
) -> tuple[str, str]:
    job = (await client.get(f"/api/v1/jobs/{job_id}", headers=headers)).json()
    return job["status"], str(job["error"])


async def test_a_benchmark_over_the_limit_is_refused_before_any_text_is_loaded(
    app: FastAPI, client: httpx.AsyncClient, env, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    pid, did, h = env
    await grow(app, pid, 11 * MB)
    refuse_loading(monkeypatch)
    response = await client.post(f"{P}/{pid}/benchmarks", json={"dataset_id": did}, headers=h)
    message = assert_too_large(response)
    assert "10 MB" in message and "chunker" in message and "embedding model" in message


@pytest.mark.parametrize(
    ("text_mb", "chunkers", "refused"),
    [
        (6, (CHUNKER,), False),
        (6, (CHUNKER, {**CHUNKER, "chunk_size": 1024}), True),  # one index per chunker
        (3, ({"method": "recursive", "chunk_size": 64, "overlap": 0},), True),  # more chunks
    ],
)
async def test_the_benchmark_limit_counts_what_is_built(
    app: FastAPI,
    client: httpx.AsyncClient,
    env,  # type: ignore[no-untyped-def]
    text_mb: int,
    chunkers: tuple[dict[str, Any], ...],
    refused: bool,
) -> None:
    pid, did, h = env
    await grow(app, pid, text_mb * MB)
    response = await client.post(
        f"{P}/{pid}/benchmarks",
        json={"dataset_id": did, "sweep": sweep(*chunkers)},
        headers=h,
    )
    if refused:
        assert_too_large(response)
    else:
        assert response.status_code == 202, response.text


async def test_a_queued_benchmark_checks_the_size_again_when_it_starts(
    app: FastAPI,
    client: httpx.AsyncClient,
    env,  # type: ignore[no-untyped-def]
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid, did, h = env
    created = await client.post(
        f"{P}/{pid}/benchmarks", json={"dataset_id": did, "sweep": sweep()}, headers=h
    )
    assert created.status_code == 202, created.text
    await grow(app, pid, 11 * MB)
    refuse_loading(monkeypatch)
    await worker.run_until_idle()
    run = (await client.get(f"/api/v1/benchmarks/{created.json()['id']}", headers=h)).json()
    assert run["status"] == "failed" and "10 MB" in run["error"], run


@pytest.mark.parametrize("job", ["evaluations", "validate", "datasets/synthesize"])
async def test_a_job_that_holds_the_texts_has_the_analysis_limit(
    app: FastAPI,
    client: httpx.AsyncClient,
    env,  # type: ignore[no-untyped-def]
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
    job: str,
) -> None:
    pid, did, h = env
    url, body = {
        "evaluations": (
            "/api/v1/evaluations",
            {"project_id": pid, "dataset_id": did, "config": {"retrieval": {"method": "keyword"}}},
        ),
        "validate": (f"{P}/{pid}/validate", {}),
        "datasets/synthesize": (f"{P}/{pid}/datasets/synthesize", {"n": 3}),
    }[job]
    created = await client.post(url, json=body, headers=h)
    assert created.status_code == 202, created.text
    job_id = created.json()["job_id"]
    await grow(app, pid, 2 * MB)
    refuse_loading(monkeypatch)

    # The queued one refuses when it starts, and a new request refuses at once.
    await worker.run_until_idle()
    status, error = await job_error(client, h, job_id)
    assert status == "failed" and "1 MB of text" in error, (status, error)
    assert_too_large(await client.post(url, json=body, headers=h))
