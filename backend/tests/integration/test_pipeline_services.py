"""What a pipeline run shares with the chunk run: chunking and embedding a chosen set of
documents, and the one-job-at-a-time guard of a project's index.

covers: F-CHK-16, F-PIP-01
"""

import uuid
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from tests.evalkit import P, make_project, make_worker

from retrivex.chunking import ChunkConfig
from retrivex.config import Settings
from retrivex.db.models.chunk import Chunk
from retrivex.db.models.document import Document
from retrivex.db.models.job import Job
from retrivex.db.models.project import Project
from retrivex.errors import AppError
from retrivex.jobs import queue
from retrivex.jobs.worker import JobContext
from retrivex.main import create_app
from retrivex.services import chunking_service, embedding_service, index_guard

SMALL = ChunkConfig(chunk_size=200, overlap=20)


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


async def claimed_context(app: FastAPI, settings: Settings, project_id: uuid.UUID) -> JobContext:
    """A running job of a pipeline kind, as its handler would see it."""
    async with app.state.sessionmaker() as session:
        owner = (await session.get_one(Project, project_id)).owner_id
        await queue.enqueue(
            session,
            owner_id=owner,
            kind=index_guard.PIPELINE_RUN_KIND,
            payload={"project_id": str(project_id)},
        )
        job = await queue.claim(session, "test-lease", kinds=[index_guard.PIPELINE_RUN_KIND])
    assert job is not None
    return JobContext(
        job_id=job.id,
        owner_id=owner,
        kind=job.kind,
        payload=dict(job.payload),
        attempt=1,
        lease="test-lease",
        sessionmaker=app.state.sessionmaker,
        settings=settings,
    )


async def chunk_sizes(app: FastAPI, project_id: uuid.UUID) -> dict[uuid.UUID, set[int]]:
    async with app.state.sessionmaker() as session:
        rows = await session.execute(
            select(Chunk.document_id, Chunk.chunk_size).where(Chunk.project_id == project_id)
        )
        sizes: dict[uuid.UUID, set[int]] = {}
        for document_id, size in rows:
            sizes.setdefault(document_id, set()).add(size)
    return sizes


async def test_chunking_and_embedding_can_be_limited_to_some_documents(
    client: httpx.AsyncClient,
    app: FastAPI,
    settings: Settings,
    signup,  # type: ignore[no-untyped-def]
) -> None:
    headers = await signup()
    worker = make_worker(app, settings)
    pid = uuid.UUID(await make_project(client, headers, worker))
    async with app.state.sessionmaker() as session:
        ids = list(await session.scalars(select(Document.id).where(Document.project_id == pid)))
    chosen = ids[0]
    ctx = await claimed_context(app, settings, pid)
    embedder = embedding_service.embedder_for(settings.default_embedding_model, settings)
    seen: list[tuple[int, int]] = []

    async def progress(position: int, total: int) -> None:
        seen.append((position, total))

    report = await chunking_service.ensure_chunks(
        ctx, pid, SMALL, embedder, None, document_ids=[chosen], on_progress=progress
    )
    assert [(f["document_id"], f["status"]) for f in report.files] == [(str(chosen), "done")]
    assert seen == [(0, 1)] and report.contextual is None and report.context_failures == 0
    sizes = await chunk_sizes(app, pid)
    assert sizes[chosen] == {200}
    assert all(sizes[other] == {512} for other in ids[1:])
    again = await chunking_service.ensure_chunks(
        ctx, pid, SMALL, embedder, None, document_ids=[chosen]
    )
    assert [f["status"] for f in again.files] == ["skipped"]

    model = embedder.model_id
    async with app.state.sessionmaker() as session:
        new = await embedding_service.count_chunks(session, pid, document_ids=[chosen])
        total = await embedding_service.count_chunks(session, pid)
        assert 0 < new < total
        assert await embedding_service.count_chunks(session, pid, document_ids=[]) == 0
        count = embedding_service.count_embedded
        assert await count(session, pid, model, document_ids=[chosen]) == 0
        assert await count(session, pid, model, document_ids=ids[1:]) == total - new

    totals: list[int] = []

    async def embedded(done: int, of: int) -> None:
        totals.append(of)

    none = await embedding_service.embed_missing(
        app.state.sessionmaker, pid, embedder, document_ids=ids[1:]
    )
    assert none.embedded == 0
    only = await embedding_service.embed_missing(
        app.state.sessionmaker, pid, embedder, document_ids=[chosen], on_progress=embedded
    )
    assert only.embedded == new and only.failed == 0 and totals[-1] == new
    async with app.state.sessionmaker() as session:
        assert await embedding_service.count_embedded(session, pid, model) == total


@pytest.mark.parametrize("kind", index_guard.INDEX_KINDS)
async def test_the_index_guard_refuses_while_a_job_of_the_project_is_active(
    client: httpx.AsyncClient,
    app: FastAPI,
    signup,  # type: ignore[no-untyped-def]
    kind: str,
) -> None:
    headers = await signup()
    pid = uuid.UUID((await client.post(P, json={"name": "guard"}, headers=headers)).json()["id"])
    async with app.state.sessionmaker() as session:
        owner = (await session.get_one(Project, pid)).owner_id
        await index_guard.require_idle_index(session, pid)  # nothing queued
        job = await queue.enqueue(
            session, owner_id=owner, kind=kind, payload={"project_id": str(pid)}
        )
    async with app.state.sessionmaker() as session:
        with pytest.raises(AppError) as refused:
            await index_guard.require_idle_index(session, pid)
        assert refused.value.status_code == 409
        assert refused.value.details == {
            "reason": "index_busy",
            "resource": "job",
            "id": str(job.id),
        }
        await index_guard.require_idle_index(session, uuid.uuid4())  # another project
    async with app.state.sessionmaker() as session:
        await queue.cancel(session, await session.get_one(Job, job.id))
        await index_guard.require_idle_index(session, pid)


async def test_a_chunk_request_is_refused_while_a_pipeline_job_is_active(
    client: httpx.AsyncClient,
    app: FastAPI,
    settings: Settings,
    signup,  # type: ignore[no-untyped-def]
) -> None:
    headers = await signup()
    worker = make_worker(app, settings)
    pid = await make_project(client, headers, worker, chunk=False)
    ctx = await claimed_context(app, settings, uuid.UUID(pid))
    resp = await client.post(f"{P}/{pid}/chunk", json={}, headers=headers)
    assert resp.status_code == 409, resp.text
    details = resp.json()["error"]["details"]
    assert details == {"reason": "index_busy", "resource": "job", "id": str(ctx.job_id)}
