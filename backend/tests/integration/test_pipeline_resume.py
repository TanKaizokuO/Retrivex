"""Resuming a run, running a single node and executing a graph that is not stored.

covers: F-PIP-09, F-PIP-10, F-PRJ-07, F-PRJ-09
"""

import asyncio
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from tests.evalkit import P, make_project, make_worker
from tests.integration.test_model_budget import PaidStub
from tests.integration.test_pipeline_runs import (
    QUERY,
    Headers,
    J,
    L,
    chunk_rows,
    create,
    forked,
    graph_of,
    job_of,
    linear,
    node,
    pipeline_status,
    read,
    reason,
    run,
    settings_for,
    start,
    statuses,
)

from retrivex.config import Settings
from retrivex.db.models.job import Job
from retrivex.db.models.pipeline import ExecutionLog, Pipeline, PipelineRun
from retrivex.jobs import queue
from retrivex.jobs.worker import JobCancelledError, JobContext, Worker
from retrivex.main import create_app
from retrivex.pipeline import nodes
from retrivex.pipeline.build import linear_graph
from retrivex.providers.embeddings.hash import HashEmbedder
from retrivex.providers.errors import ProviderError
from retrivex.providers.llm.base import Message, RawCompletion, Usage
from retrivex.rerank.base import RerankerFailed
from retrivex.rerank.bm25 import BM25Reranker
from retrivex.services import embedding_service, pipeline_service

E = "/api/v1/pipeline/execute"


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return settings_for(database_url, tmp_path / "uploads")


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def worker(app: FastAPI, settings: Settings) -> Worker:
    return make_worker(app, settings)


@pytest.fixture
async def env(  # type: ignore[no-untyped-def]
    client: httpx.AsyncClient, signup, worker: Worker
) -> tuple[Headers, str]:
    """A signed-in user with the sample corpus, processed but not chunked."""
    headers = await signup()
    return headers, await make_project(client, headers, worker, chunk=False)


class Priced(PaidStub):
    """Every call costs a quarter."""

    async def _complete(self, messages: list[Message], **kwargs: Any) -> RawCompletion:
        self.calls += 1
        return RawCompletion(
            text="It takes five days [1].", model="stub", usage=Usage(1, 1), cost_usd=0.25
        )


def use_llm(monkeypatch: pytest.MonkeyPatch, stub: PaidStub) -> PaidStub:
    monkeypatch.setattr(nodes, "get_llm", lambda settings: stub)
    return stub


def break_reranker(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Every BM25 rerank fails until the returned function is called."""
    real = BM25Reranker.rerank

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RerankerFailed("the model did not answer", cause="test")

    monkeypatch.setattr(BM25Reranker, "rerank", broken)
    return lambda: monkeypatch.setattr(BM25Reranker, "rerank", real)


async def resume(
    client: httpx.AsyncClient, headers: Headers, pipeline: str, run_id: str
) -> httpx.Response:
    return await client.post(f"{L}/{pipeline}/runs/{run_id}/resume", headers=headers)


async def resumed(
    client: httpx.AsyncClient, headers: Headers, worker: Worker, pipeline: str, run_id: str
) -> dict[str, Any]:
    response = await resume(client, headers, pipeline, run_id)
    assert response.status_code == 202, response.text
    assert response.json()["run_id"] == run_id
    await worker.run_until_idle()
    return await read(client, headers, pipeline, run_id)


async def step(
    client: httpx.AsyncClient, headers: Headers, pipeline: str, node_id: str, **body: Any
) -> httpx.Response:
    return await client.post(f"{L}/{pipeline}/nodes/{node_id}/run", json=body, headers=headers)


def node_ids(graph: dict[str, Any]) -> dict[str, str]:
    """type -> id of a graph with one node of each type."""
    return {n["type"]: n["id"] for n in graph["nodes"]}


async def counts(app: FastAPI) -> tuple[int, int, int]:
    """(pipelines, runs, pipeline jobs)."""
    async with app.state.sessionmaker() as session:
        out = []
        for stmt in (
            select(func.count()).select_from(Pipeline),
            select(func.count()).select_from(PipelineRun),
            select(func.count()).select_from(Job).where(Job.kind.like("pipeline.%")),
        ):
            out.append((await session.execute(stmt)).scalar_one())
    return out[0], out[1], out[2]


def reused(result: dict[str, Any]) -> dict[str, bool]:
    return {i: s["reused"] for i, s in result["node_states"].items()}


# -- resume ---------------------------------------------------------------------------------------


async def test_a_resume_runs_and_pays_only_what_was_left(
    client: httpx.AsyncClient,
    app: FastAPI,
    worker: Worker,
    user_id_of,  # type: ignore[no-untyped-def]
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = use_llm(monkeypatch, PaidStub())
    repair = break_reranker(monkeypatch)
    headers, project = env
    pipeline = await create(client, headers, forked(), project)
    first = await run(client, headers, worker, pipeline)
    assert first["status"] == "failed" and stub.calls == 1
    chunk_ids = {r.id for r in await chunk_rows(app, project)}
    repair()

    accepted = await resume(client, headers, pipeline, first["id"])
    assert accepted.status_code == 202, accepted.text
    assert accepted.json()["job_id"] != first["job_id"]
    queued = await read(client, headers, pipeline, first["id"])
    assert queued["status"] == "pending" and queued["resumes"] == 1
    assert queued["job_id"] == accepted.json()["job_id"]
    for stale in ("error", "output", "started_at", "completed_at", "total_cost_usd"):
        assert queued[stale] is None, stale
    assert queued["node_states"]["gen"] == {**first["node_states"]["gen"], "reused": True}
    assert {queued["node_states"][i]["status"] for i in ("rr", "gen-rr")} == {"pending"}
    assert queued["node_states"]["rr"]["error"] is None
    assert queued["node_states"]["gen-rr"]["blocked_by"] is None
    assert await pipeline_status(app, pipeline) == "running"

    await worker.run_until_idle()
    result = await read(client, headers, pipeline, first["id"])
    assert result["status"] == "completed", result["node_states"]
    assert result["error"] is None and result["completed_at"]
    assert reused(result) == {
        "src": True,
        "chk": True,
        "emb": True,
        "ret": True,
        "gen": True,
        "rr": False,
        "gen-rr": False,
    }
    assert stub.calls == 2
    assert await app.state.usage.used(uuid.UUID(await user_id_of(headers))) == 2
    assert {r.id for r in await chunk_rows(app, project)} == chunk_ids
    assert {a["node_id"] for a in result["output"]["answers"]} == {"gen", "gen-rr"}
    # the failed attempt may have paid for a call: the total stays unknown
    assert result["output"]["total_cost_usd"] is None and result["total_cost_usd"] is None
    assert await pipeline_status(app, pipeline) == "completed"
    assert (await job_of(client, headers, result["job_id"]))["status"] == "completed"
    messages = [e["message"] for e in result["logs"]]
    assert "Pipeline run resumed" in messages and messages[-1] == "Pipeline run completed"
    # reused nodes are not logged as run again
    completed = [e["node_id"] for e in result["logs"] if e["message"] == "Node completed"]
    assert len(completed) == len(set(completed)) == 7
    body = (await client.get(f"{L}/{pipeline}/runs/{first['id']}", headers=headers)).text
    assert "checkpoints" not in body and "earlier_cost" not in body

    again = await resume(client, headers, pipeline, first["id"])
    assert reason(again) == (409, "run_not_resumable")


async def test_a_run_cancelled_before_it_started_resumes_with_a_known_cost(
    client: httpx.AsyncClient, app: FastAPI, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    accepted = (await start(client, headers, pipeline)).json()
    early = await resume(client, headers, pipeline, accepted["run_id"])
    assert reason(early) == (409, "run_not_resumable")  # still pending
    assert (await client.post(f"{J}/{accepted['job_id']}/cancel", headers=headers)).is_success

    result = await resumed(client, headers, worker, pipeline, accepted["run_id"])
    assert result["status"] == "completed", result["node_states"]
    assert not any(reused(result).values())
    assert result["output"]["total_cost_usd"] == 0.0
    assert await pipeline_status(app, pipeline) == "completed"


async def test_a_resume_keeps_the_graph_of_its_version(
    client: httpx.AsyncClient,
    app: FastAPI,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repair = break_reranker(monkeypatch)
    headers, project = env
    graph = linear(reranker={})
    pipeline = await create(client, headers, graph, project)
    first = await run(client, headers, worker, pipeline)
    assert first["status"] == "failed"
    repair()
    edited = await client.patch(
        f"{L}/{pipeline}",
        json=linear(reranker={"top_k": 1}, chunker={"chunk_size": 200, "overlap": 20}),
        headers=headers,
    )
    assert edited.json()["version"] == 2

    result = await resumed(client, headers, worker, pipeline, first["id"])
    assert result["status"] == "completed", result["node_states"]
    assert result["version"] == 1
    assert len(result["node_states"][node_ids(graph)["reranker"]]["output"]["results"]) == 5
    assert {r.chunk_size for r in await chunk_rows(app, project)} == {512}
    assert await pipeline_status(app, pipeline) == "draft"  # the run says nothing of version 2


@pytest.mark.parametrize("change", ["rechunk", "delete", "delete_while_queued"])
async def test_nothing_is_reused_when_the_chunks_changed(
    client: httpx.AsyncClient,
    app: FastAPI,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    change: str,
) -> None:
    repair = break_reranker(monkeypatch)
    headers, project = env
    pipeline = await create(client, headers, linear(reranker={}), project)
    first = await run(client, headers, worker, pipeline)
    assert first["status"] == "failed"
    repair()

    async def delete_a_document() -> None:
        documents = (await client.get(f"{P}/{project}/documents", headers=headers)).json()
        url = f"/api/v1/documents/{documents['items'][0]['id']}"
        assert (await client.delete(url, headers=headers)).is_success

    if change == "rechunk":
        forced = await client.post(f"{P}/{project}/chunk", json={"force": True}, headers=headers)
        assert forced.status_code == 202, forced.text
        busy = await resume(client, headers, pipeline, first["id"])
        assert reason(busy) == (409, "index_busy")
        await worker.run_until_idle()
    elif change == "delete":
        await delete_a_document()

    caplog.set_level(logging.WARNING, logger="retrivex.services.pipeline_service")
    accepted = await resume(client, headers, pipeline, first["id"])
    assert accepted.status_code == 202, accepted.text
    if change == "delete_while_queued":
        await delete_a_document()
    await worker.run_until_idle()
    result = await read(client, headers, pipeline, first["id"])

    assert result["status"] == "completed", result["node_states"]
    assert not any(reused(result).values())
    warnings = [e for e in result["logs"] if e["message"] == pipeline_service.CHANGED_SINCE]
    assert len(warnings) == 1 and warnings[0]["level"] == "warning"
    assert [r for r in caplog.records if r.message == pipeline_service.CHANGED_SINCE]
    source = next(s for s in result["node_states"].values() if s["type"] == "source")
    before = next(s for s in first["node_states"].values() if s["type"] == "source")
    gone = 0 if change == "rechunk" else 1
    assert source["output"]["documents"] == before["output"]["documents"] - gone


async def test_the_total_keeps_what_dropped_nodes_spent(
    client: httpx.AsyncClient,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = use_llm(monkeypatch, Priced())
    headers, project = env
    pipeline = await create(client, headers, linear(), project)

    async def crash(*args: Any) -> None:
        raise RuntimeError("stopped after the last node")

    finish = pipeline_service._finish
    monkeypatch.setattr(pipeline_service, "_finish", crash)
    first = await run(client, headers, worker, pipeline)
    monkeypatch.setattr(pipeline_service, "_finish", finish)
    assert first["status"] == "failed" and set(statuses(first).values()) == {"completed"}
    assert first["output"]["total_cost_usd"] == 0.25

    # everything completed: the resume runs nothing and pays nothing
    second = await resumed(client, headers, worker, pipeline, first["id"])
    assert second["status"] == "completed" and all(reused(second).values())
    assert stub.calls == 1 and second["output"]["total_cost_usd"] == 0.25

    monkeypatch.setattr(pipeline_service, "_finish", crash)
    third = await run(client, headers, worker, pipeline)
    monkeypatch.setattr(pipeline_service, "_finish", finish)
    documents = (await client.get(f"{P}/{project}/documents", headers=headers)).json()["items"]
    url = f"/api/v1/documents/{documents[0]['id']}"
    assert (await client.delete(url, headers=headers)).is_success
    fourth = await resumed(client, headers, worker, pipeline, third["id"])
    assert fourth["status"] == "completed" and not any(reused(fourth).values())
    assert stub.calls == 3  # first run, third run, and its generator again
    assert fourth["output"]["total_cost_usd"] == 0.5


async def test_only_the_missing_chunks_are_embedded_again(
    client: httpx.AsyncClient,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = HashEmbedder.embed_documents
    embedded: list[int] = []

    async def first_batch_only(self: HashEmbedder, texts: list[str]) -> list[list[float]]:
        if embedded:
            raise ProviderError("no more", provider="hash")
        embedded.append(len(texts))
        return await real(self, texts)

    monkeypatch.setattr(embedding_service, "MAX_BATCH", 4)
    monkeypatch.setattr(HashEmbedder, "embed_documents", first_batch_only)
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    first = await run(client, headers, worker, pipeline)
    failed = next(s for s in first["node_states"].values() if s["type"] == "embedder")
    assert failed["error"]["code"] == "embedding_incomplete", failed

    async def count(self: HashEmbedder, texts: list[str]) -> list[list[float]]:
        embedded.append(len(texts))
        return await real(self, texts)

    monkeypatch.setattr(HashEmbedder, "embed_documents", count)
    result = await resumed(client, headers, worker, pipeline, first["id"])
    assert result["status"] == "completed", result["node_states"]
    by_type = {s["type"]: s for s in result["node_states"].values()}
    chunks = by_type["embedder"]["output"]["chunks"]
    assert chunks > 4 and by_type["embedder"]["output"]["embedded_now"] == chunks - 4
    assert sum(embedded) == chunks  # no chunk was embedded twice
    assert by_type["chunker"]["reused"] and not by_type["embedder"]["reused"]


async def test_the_estimate_of_a_resume_covers_only_what_is_left(
    database_url: str,
    tmp_path: Path,
    client: httpx.AsyncClient,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_llm(monkeypatch, PaidStub())
    break_reranker(monkeypatch)
    headers, project = env
    pipeline = await create(client, headers, forked(), project)
    other = await create(client, headers, forked(), project)
    first = await run(client, headers, worker, pipeline)  # one paid call made
    assert first["status"] == "failed"

    def paid(cap: int) -> FastAPI:
        return create_app(
            Settings(
                database_url=database_url,
                environment="test",
                upload_dir=str(tmp_path / "uploads"),
                llm_provider="openai_compat",
                llm_base_url="http://llm.invalid/v1",
                daily_model_call_cap=cap,
            )
        )

    for cap, expected in ((1, 429), (2, 202)):
        app = paid(cap)
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
                # a whole run makes two calls, one more than is left today
                assert (await start(http, headers, other)).status_code in (400, 429)
                response = await resume(http, headers, pipeline, first["id"])
                assert response.status_code == expected, response.text
        finally:
            await app.state.engine.dispose()
        if expected != 202:
            assert await read(client, headers, pipeline, first["id"]) == first


async def test_resume_checks_the_version_again(
    client: httpx.AsyncClient,
    app: FastAPI,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    break_reranker(monkeypatch)
    headers, project = env
    documents = (await client.get(f"{P}/{project}/documents", headers=headers)).json()["items"]
    chosen = documents[0]["id"]
    graph = linear(source={"mode": "documents", "document_ids": [chosen]}, reranker={})
    pipeline = await create(client, headers, graph, project)
    first = await run(client, headers, worker, pipeline)
    assert (await client.delete(f"/api/v1/documents/{chosen}", headers=headers)).is_success
    before = await counts(app)

    response = await resume(client, headers, pipeline, first["id"])
    assert reason(response) == (400, "invalid_pipeline")
    assert await counts(app) == before
    assert await read(client, headers, pipeline, first["id"]) == first


async def test_resume_of_another_users_or_pipelines_run_is_not_found(
    client: httpx.AsyncClient,
    app: FastAPI,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
    env: tuple[Headers, str],
) -> None:
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    accepted = (await start(client, headers, pipeline)).json()
    assert (await client.post(f"{J}/{accepted['job_id']}/cancel", headers=headers)).is_success
    run_id = accepted["run_id"]
    before = await counts(app)

    other = await signup("b@example.com")
    theirs = await create(client, other, linear(), None)
    second = await create(client, headers, linear(), project)
    for who, where in ((other, pipeline), (other, theirs), (headers, second)):
        assert (await resume(client, who, where, run_id)).status_code == 404
    assert (await resume(client, headers, pipeline, str(uuid.uuid4()))).status_code == 404
    assert (await client.post(f"{L}/{pipeline}/runs/{run_id}/resume")).status_code == 401
    assert (await counts(app))[1:] == before[1:]


@pytest.mark.parametrize("rival", ["resume", "run", "run_elsewhere"])
async def test_one_of_two_simultaneous_starts_wins(
    client: httpx.AsyncClient,
    app: FastAPI,
    worker: Worker,
    env: tuple[Headers, str],
    rival: str,
) -> None:
    headers, project = env
    elsewhere = await make_project(client, headers, worker, chunk=False)
    pipeline = await create(client, headers, linear(), project)
    accepted = (await start(client, headers, pipeline)).json()
    assert (await client.post(f"{J}/{accepted['job_id']}/cancel", headers=headers)).is_success
    run_id = accepted["run_id"]

    for _ in range(4):
        other = (
            resume(client, headers, pipeline, run_id)
            if rival == "resume"
            else start(client, headers, pipeline)
            if rival == "run"
            else start(client, headers, pipeline, project_id=elsewhere)
        )
        both = await asyncio.gather(resume(client, headers, pipeline, run_id), other)
        assert sorted(r.status_code for r in both) == [202, 409], [r.text for r in both]
        refused = next(r for r in both if r.status_code == 409)
        assert reason(refused)[1] in ("index_busy", "run_active", "run_not_resumable")
        winner = next(r for r in both if r.status_code == 202).json()
        async with app.state.sessionmaker() as session:
            active = await session.execute(
                select(func.count())
                .select_from(Job)
                .where(Job.kind == "pipeline.run", Job.status.in_(queue.ACTIVE_STATUSES))
            )
            assert active.scalar_one() == 1
        response = await client.post(f"{J}/{winner['job_id']}/cancel", headers=headers)
        assert response.is_success


async def test_the_first_claim_cannot_touch_a_resumed_run(
    client: httpx.AsyncClient, app: FastAPI, settings: Settings, worker: Worker, env: Any
) -> None:
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    accepted = (await start(client, headers, pipeline)).json()
    run_id = uuid.UUID(accepted["run_id"])
    async with app.state.sessionmaker() as session:
        job = await queue.claim(session, "dead-claim")
        assert job is not None
        job.heartbeat_at = datetime.now(UTC) - timedelta(minutes=2)
        await session.commit()
    await worker.requeue_stale()
    assert (await resume(client, headers, pipeline, accepted["run_id"])).status_code == 202
    queued = await read(client, headers, pipeline, accepted["run_id"])

    old = JobContext(
        job_id=job.id,
        owner_id=job.owner_id,
        kind=job.kind,
        payload=dict(job.payload),
        attempt=1,
        lease="dead-claim",
        sessionmaker=app.state.sessionmaker,
        settings=settings,
    )
    async with app.state.sessionmaker() as session:
        row = await session.get_one(PipelineRun, run_id)
    store = pipeline_service.DbRunStore(old, row, linear_graph(reranker=False))
    with pytest.raises(JobCancelledError):
        await store.save({}, "late", {"value": "late"})
    with pytest.raises(JobCancelledError):
        await pipeline_service.run_pipeline(old)
    with pytest.raises(JobCancelledError):
        await pipeline_service._finish(old, row, "failed", "late", None)
    # the hook of the first job settles only its own run
    for why in ("cancelled", "stalled"):
        async with app.state.sessionmaker() as session:
            await pipeline_service._settle_run(session, job.id, dict(job.payload), why)
            await session.commit()
    assert await read(client, headers, pipeline, accepted["run_id"]) == queued

    await worker.run_until_idle()
    result = await read(client, headers, pipeline, accepted["run_id"])
    assert result["status"] == "completed", result["node_states"]


# -- a single node --------------------------------------------------------------------------------


async def test_a_single_step_runs_the_node_and_its_ancestors(
    client: httpx.AsyncClient,
    app: FastAPI,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = use_llm(monkeypatch, PaidStub())
    headers, project = env
    graph = linear()
    ids = node_ids(graph)
    pipeline = await create(client, headers, graph, project)

    response = await step(client, headers, pipeline, ids["chunker"])  # no query
    assert response.status_code == 202, response.text
    await worker.run_until_idle()
    result = await read(client, headers, pipeline, response.json()["run_id"])
    assert result["status"] == "completed", result["node_states"]
    assert result["mode"] == "node" and result["target_node_id"] == ids["chunker"]
    assert result["query"] is None
    assert set(result["node_states"]) == {ids["source"], ids["chunker"]}
    assert await chunk_rows(app, project)
    assert await pipeline_status(app, pipeline) == "draft"  # a part is not the pipeline

    without = await step(client, headers, pipeline, ids["retriever"])
    assert reason(without) == (400, "query_required")
    response = await step(client, headers, pipeline, ids["retriever"], query=QUERY)
    await worker.run_until_idle()
    result = await read(client, headers, pipeline, response.json()["run_id"])
    assert result["status"] == "completed", result["node_states"]
    assert ids["generator"] not in result["node_states"] and stub.calls == 0
    assert result["node_states"][ids["retriever"]]["output"]["results"]
    assert result["output"]["answers"] == []

    full = await run(client, headers, worker, pipeline)
    assert full["mode"] == "full" and await pipeline_status(app, pipeline) == "completed"
    response = await step(client, headers, pipeline, ids["source"])
    assert await pipeline_status(app, pipeline) == "completed"
    assert (
        await client.post(f"{J}/{response.json()['job_id']}/cancel", headers=headers)
    ).is_success
    assert await pipeline_status(app, pipeline) == "completed"


async def test_a_failed_single_step_resumes_as_a_single_step(
    client: httpx.AsyncClient,
    app: FastAPI,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repair = break_reranker(monkeypatch)
    headers, project = env
    graph = linear(reranker={})
    ids = node_ids(graph)
    pipeline = await create(client, headers, graph, project)
    response = await step(client, headers, pipeline, ids["reranker"], query=QUERY)
    await worker.run_until_idle()
    first = await read(client, headers, pipeline, response.json()["run_id"])
    assert first["status"] == "failed" and await pipeline_status(app, pipeline) == "draft"
    repair()

    result = await resumed(client, headers, worker, pipeline, first["id"])
    assert result["status"] == "completed", result["node_states"]
    assert result["mode"] == "node" and set(result["node_states"]) == set(first["node_states"])
    assert ids["generator"] not in result["node_states"]
    assert result["node_states"][ids["retriever"]]["reused"]
    assert await pipeline_status(app, pipeline) == "draft"


async def test_a_single_step_that_cannot_start_is_refused(
    client: httpx.AsyncClient,
    app: FastAPI,
    signup,  # type: ignore[no-untyped-def]
    env: tuple[Headers, str],
) -> None:
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    source = node_ids(linear())["source"]
    assert (await step(client, headers, pipeline, "nope")).status_code == 404
    other = await signup("b@example.com")
    assert (await step(client, other, pipeline, source)).status_code == 404
    theirs = await create(client, other, linear(), None)
    response = await step(client, other, theirs, source, project_id=project)
    assert response.status_code == 404
    broken = await create(client, headers, graph_of([node("src", "source")]), project)
    assert reason(await step(client, headers, broken, "src")) == (400, "invalid_pipeline")
    assert (await counts(app))[1:] == (0, 0)


# -- execute --------------------------------------------------------------------------------------


def execute_body(graph: dict[str, Any], project: str | None, query: str = QUERY) -> dict[str, Any]:
    return {
        "nodes": graph["nodes"],
        "edges": graph["edges"],
        "config": {"query": query},
        "project_id": project,
    }


async def executed(
    client: httpx.AsyncClient, headers: Headers, worker: Worker, body: dict[str, Any]
) -> dict[str, Any]:
    response = await client.post(E, json=body, headers=headers)
    assert response.status_code == 202, response.text
    await worker.run_until_idle()
    return await job_of(client, headers, response.json()["job_id"])


async def test_execute_returns_the_results_and_stores_no_run(
    client: httpx.AsyncClient,
    app: FastAPI,
    worker: Worker,
    user_id_of,  # type: ignore[no-untyped-def]
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    stub = use_llm(monkeypatch, PaidStub())
    headers, project = env
    graph = forked()
    caplog.set_level(logging.DEBUG, logger="retrivex")
    job = await executed(
        client, headers, worker, execute_body(graph, project, "zebraquery refunds")
    )
    assert job["status"] == "completed" and job["kind"] == "pipeline.execute", job
    assert job["max_attempts"] == 1 and job["progress"] == 100
    result = job["result"]
    assert result["status"] == "success" and result["errors"] == {}
    assert set(result["results"]) == {n["id"] for n in graph["nodes"]}
    assert result["results"]["gen"]["status"] == "ok" and result["results"]["ret"]["results"]
    assert stub.calls == 2
    assert await app.state.usage.used(uuid.UUID(await user_id_of(headers))) == 2
    assert await counts(app) == (0, 0, 1)
    assert "checkpoints" not in json.dumps(job)
    async with app.state.sessionmaker() as session:
        assert not (await session.execute(select(ExecutionLog))).first()
    text = result["results"]["ret"]["results"][0]["preview"][:60]
    for record in caplog.records:
        line = json.dumps(record.__dict__, default=str)
        assert "zebraquery" not in line and text not in line


async def test_execute_keeps_the_other_results_when_a_node_fails(
    client: httpx.AsyncClient,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    break_reranker(monkeypatch)
    headers, project = env
    job = await executed(client, headers, worker, execute_body(forked(), project))
    assert job["status"] == "completed" and job["error"] is None, job
    result = job["result"]
    assert result["status"] == "failed"
    assert result["errors"] == {
        "rr": {"code": "reranker_failed", "message": "the model did not answer"}
    }
    assert set(result["results"]) == {"src", "chk", "emb", "ret", "gen"}


async def test_execute_refuses_what_a_run_would(
    client: httpx.AsyncClient,
    app: FastAPI,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
    env: tuple[Headers, str],
) -> None:
    headers, project = env
    graph = linear()

    async def post(body: dict[str, Any], who: Headers = headers) -> httpx.Response:
        return await client.post(E, json=body, headers=who)

    def codes(response: httpx.Response) -> list[str]:
        assert reason(response) == (400, "invalid_pipeline"), response.text
        return [e["code"] for e in response.json()["error"]["details"]["errors"]]

    cycle = graph_of([node("src", "source"), node("chk", "chunker")], "src>chk", "chk>src")
    assert "cycle" in codes(await post(execute_body(cycle, project)))
    anonymous = {"nodes": [{"type": "source", "config": {}}], "edges": []}
    assert "invalid_node" in codes(await post(execute_body(anonymous, project)))
    crowd = {"nodes": [node(f"n{i}", "source") for i in range(31)], "edges": []}
    assert codes(await post(execute_body(crowd, project))) == ["too_large"]
    assert codes(await post(execute_body(graph, None))) == ["project_required"]
    for query in ("", "  "):
        response = await post(execute_body(graph, project, query))
        assert reason(response) == (400, "query_required")
    without = {k: v for k, v in execute_body(graph, project).items() if k != "config"}
    assert reason(await post(without)) == (400, "query_required")
    for body in (
        {"nodes": [node(f"n{i}", "source") for i in range(201)], "edges": []},
        execute_body(graph, project, "x" * 2001),
        execute_body(graph, project, "a\u0000b"),
        {**execute_body(graph, project), "settings": {}},
    ):
        assert (await post({"project_id": project, **body})).status_code == 422
    huge = execute_body(graph, project)
    huge["padding"] = "x" * (9 * 1024 * 1024)
    assert (await post(huge)).status_code == 413

    other = await signup("b@example.com")
    assert (await post(execute_body(graph, project), other)).status_code == 404
    theirs = await make_project(client, other, worker, chunk=False)
    documents = (await client.get(f"{P}/{project}/documents", headers=headers)).json()["items"]
    stolen = linear(source={"mode": "documents", "document_ids": [documents[0]["id"]]})
    assert codes(await post(execute_body(stolen, theirs), other)) == ["document_not_in_project"]
    assert (await client.post(E, json=execute_body(graph, project))).status_code == 401
    assert await counts(app) == (0, 0, 0)


async def test_execute_takes_the_project_index_and_can_be_cancelled(
    client: httpx.AsyncClient,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers, project = env
    running = asyncio.Event()

    async def never(*args: Any, **kwargs: Any) -> Any:
        running.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(nodes, "generate_answer", never)
    pipeline = await create(client, headers, linear(), project)
    accepted = (await client.post(E, json=execute_body(linear(), project), headers=headers)).json()
    for response in (
        await start(client, headers, pipeline),
        await client.post(E, json=execute_body(linear(), project), headers=headers),
        await client.post(f"{P}/{project}/chunk", json={}, headers=headers),
    ):
        assert reason(response) == (409, "index_busy")

    task = asyncio.create_task(worker.run_one())
    await asyncio.wait_for(running.wait(), 30)
    url = f"{J}/{accepted['job_id']}/cancel"
    assert (await client.post(url, headers=headers)).is_success
    assert await asyncio.wait_for(task, 10) is True
    job = await job_of(client, headers, accepted["job_id"])
    assert job["status"] == "cancelled" and job["result"] is None
    assert (await start(client, headers, pipeline)).status_code == 202
