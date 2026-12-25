"""Running a stored pipeline: the node executors, the `pipeline.run` job and the run routes.

covers: F-PIP-02, F-PIP-03, F-PIP-04, F-PIP-05, F-PIP-06, F-PIP-07, F-PRJ-08, F-CHK-16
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

from retrivex.config import Settings
from retrivex.db.models.chunk import Chunk
from retrivex.db.models.job import Job
from retrivex.db.models.pipeline import ExecutionLog, Pipeline, PipelineRun
from retrivex.db.models.project import Project
from retrivex.jobs import queue
from retrivex.jobs import routes as job_routes
from retrivex.jobs.worker import JobCancelledError, JobContext, Worker
from retrivex.main import create_app
from retrivex.pipeline import nodes
from retrivex.pipeline.build import linear_graph
from retrivex.providers.errors import ProviderError
from retrivex.providers.llm.base import LLMTask, Message, RawCompletion
from retrivex.rerank.base import RerankerFailed
from retrivex.rerank.bm25 import BM25Reranker
from retrivex.retrieval import registry
from retrivex.services import pipeline_service

L = "/api/v1/pipelines"
J = "/api/v1/jobs"
QUERY = "How long do refunds take?"
Headers = dict[str, str]


def settings_for(database_url: str, upload_dir: Path, **extra: Any) -> Settings:
    return Settings(
        database_url=database_url,
        environment="test",
        upload_dir=str(upload_dir),
        job_backoff_base_seconds=0,
        job_poll_interval_seconds=0.05,
        llm_provider="fake",
        **extra,
    )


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


def node(node_id: str, node_type: str, **config: Any) -> dict[str, Any]:
    return {"id": node_id, "type": node_type, "config": config}


def graph_of(nodes_: list[dict[str, Any]], *edges: str) -> dict[str, Any]:
    pairs = [edge.split(">") for edge in edges]
    return {"nodes": nodes_, "edges": [{"source": a, "target": b} for a, b in pairs]}


def linear(**configs: Any) -> dict[str, Any]:
    configs.setdefault("reranker", False)
    return linear_graph(**configs).model_dump(mode="json")


def forked(**generators: dict[str, Any]) -> dict[str, Any]:
    """One retriever feeding a BM25 reranker with its generator, and a generator of its own."""
    return graph_of(
        [
            node("src", "source"),
            node("chk", "chunker"),
            node("emb", "embedder"),
            node("ret", "retriever"),
            node("rr", "reranker"),
            node("gen-rr", "generator", **generators.get("rr", {})),
            node("gen", "generator", **generators.get("direct", {})),
        ],
        "src>chk",
        "chk>emb",
        "emb>ret",
        "ret>rr",
        "rr>gen-rr",
        "ret>gen",
    )


async def create(
    client: httpx.AsyncClient, headers: Headers, graph: dict[str, Any], project: str | None
) -> str:
    body = {"name": "p", "project_id": project, **graph}
    response = await client.post(L, json=body, headers=headers)
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def start(
    client: httpx.AsyncClient, headers: Headers, pipeline: str, **body: Any
) -> httpx.Response:
    return await client.post(f"{L}/{pipeline}/runs", json={"query": QUERY, **body}, headers=headers)


async def read(
    client: httpx.AsyncClient, headers: Headers, pipeline: str, run: str
) -> dict[str, Any]:
    response = await client.get(f"{L}/{pipeline}/runs/{run}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


async def run(
    client: httpx.AsyncClient,
    headers: Headers,
    worker: Worker,
    pipeline: str,
    **body: Any,
) -> dict[str, Any]:
    response = await start(client, headers, pipeline, **body)
    assert response.status_code == 202, response.text
    await worker.run_until_idle()
    return await read(client, headers, pipeline, response.json()["run_id"])


async def job_of(client: httpx.AsyncClient, headers: Headers, job_id: str) -> dict[str, Any]:
    return (await client.get(f"{J}/{job_id}", headers=headers)).json()  # type: ignore[no-any-return]


def outputs(result: dict[str, Any], node_type: str) -> list[dict[str, Any]]:
    return [s["output"] for s in result["node_states"].values() if s["type"] == node_type]


def statuses(result: dict[str, Any]) -> dict[str, str]:
    return {i: s["status"] for i, s in result["node_states"].items()}


async def chunk_rows(app: FastAPI, project: str) -> list[Chunk]:
    async with app.state.sessionmaker() as session:
        stmt = select(Chunk).where(Chunk.project_id == uuid.UUID(project))
        return list((await session.execute(stmt)).scalars())


async def pipeline_status(app: FastAPI, pipeline: str) -> str:
    async with app.state.sessionmaker() as session:
        return (await session.get_one(Pipeline, uuid.UUID(pipeline))).status


# -- the nodes ------------------------------------------------------------------------------------


async def test_every_retriever_runs_a_linear_pipeline(
    client: httpx.AsyncClient, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    assert registry.available_names()
    for name in registry.available_names():
        pipeline = await create(client, headers, linear(retriever={"primary": name}), project)
        result = await run(client, headers, worker, pipeline)
        assert result["status"] == "completed", (name, result["error"], result["node_states"])
        (retrieved,) = outputs(result, "retriever")
        assert retrieved["results"], name
        assert [r["rank"] for r in retrieved["results"]] == list(
            range(1, len(retrieved["results"]) + 1)
        )
        assert all(len(r["preview"]) <= 203 and r["filename"] for r in retrieved["results"])
        (answer,) = result["output"]["answers"]
        assert answer["status"] == "ok" and answer["citations"], name
        assert answer["citations"][0]["filename"]
        assert result["output"]["total_cost_usd"] == 0.0


async def test_a_run_reports_every_node_and_leaks_no_checkpoint(
    client: httpx.AsyncClient,
    app: FastAPI,
    worker: Worker,
    env: tuple[Headers, str],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers, project = env
    secret = "zebraquery refunds"
    held: dict[str, Any] = {}  # the checkpoints as they were before the run ended
    finish = pipeline_service._finish

    async def spy(ctx: JobContext, run: PipelineRun, *rest: Any) -> None:
        async with ctx.sessionmaker() as session:
            column = select(PipelineRun.checkpoints).where(PipelineRun.id == run.id)
            held.update((await session.execute(column)).scalar_one())
        await finish(ctx, run, *rest)

    monkeypatch.setattr(pipeline_service, "_finish", spy)
    pipeline = await create(client, headers, linear(reranker={}), project)
    caplog.set_level(logging.DEBUG, logger="retrivex")
    started = await start(client, headers, pipeline, query=secret)
    assert started.status_code == 202, started.text
    await worker.run_until_idle()
    accepted = started.json()
    result = await read(client, headers, pipeline, accepted["run_id"])

    assert result["status"] == "completed", result["node_states"]
    assert result["query"] == secret and result["version"] == 1 and result["mode"] == "full"
    assert set(statuses(result).values()) == {"completed"} and len(result["node_states"]) == 7
    assert await pipeline_status(app, pipeline) == "completed"
    job = await job_of(client, headers, accepted["job_id"])
    assert job["status"] == "completed" and job["max_attempts"] == 1
    assert job["result"] == {"run_id": accepted["run_id"], "status": "completed"}

    by_type = {s["type"]: s for s in result["node_states"].values()}
    assert by_type["source"]["output"]["documents"] > 0
    assert by_type["source"]["output"]["total_chars"] > 0
    chunked = by_type["chunker"]["output"]
    assert chunked["chunks"] == len(await chunk_rows(app, project))
    assert chunked["rechunked"] == chunked["documents"] and chunked["status"] == "ok"
    embedded = by_type["embedder"]["output"]
    assert embedded["embedded_now"] == embedded["chunks"] == chunked["chunks"]
    assert embedded["dim"] == 384 and embedded["truncated_chunks"] == 0
    store = by_type["vector_store"]["output"]
    assert store["ann_index"] is True and store["chunks"] == chunked["chunks"]
    # a BM25 reranker follows: the retriever brings its candidates, the reranker keeps 5
    assert len(by_type["retriever"]["output"]["results"]) == min(20, chunked["chunks"])
    reranked = by_type["reranker"]["output"]
    assert reranked["implementation"] == "bm25" and reranked["score_kind"] == "lexical"
    assert len(reranked["results"]) == 5
    assert by_type["generator"]["provider"] == "fake"

    messages = [e["message"] for e in result["logs"]]
    assert messages[0] == "Pipeline run queued" and messages[-1] == "Pipeline run completed"
    assert messages.count("Node started") == messages.count("Node completed") == 7

    listed = (await client.get(f"{L}/{pipeline}/runs", headers=headers)).json()
    assert listed["total"] == 1 and listed["per_page"] == 20
    assert listed["items"][0]["id"] == accepted["run_id"]
    assert listed["items"][0]["total_cost_usd"] == 0.0

    # checkpoints hold full chunk text, are dropped once the run completes and appear in no
    # response
    async with app.state.sessionmaker() as session:
        stored_checkpoints = (
            await session.execute(
                select(PipelineRun.checkpoints).where(
                    PipelineRun.id == uuid.UUID(accepted["run_id"])
                )
            )
        ).scalar_one()
    assert stored_checkpoints == {}
    checkpoints = held
    assert set(checkpoints) == set(result["node_states"])
    retriever_id = next(i for i, s in result["node_states"].items() if s["type"] == "retriever")
    saved = nodes.load_value("retriever", checkpoints[retriever_id])
    assert nodes.dump_chunks(saved.chunks) == checkpoints[retriever_id]["chunks"]
    long_text = max((c.text for c in saved.chunks), key=len)
    assert len(long_text) > 200
    fragment = json.dumps(long_text)[1:-1]
    for url in (
        f"{L}/{pipeline}",
        f"{L}/{pipeline}/runs",
        f"{L}/{pipeline}/runs/{accepted['run_id']}",
        f"{J}/{accepted['job_id']}",
        J,
    ):
        body = (await client.get(url, headers=headers)).text
        assert "checkpoints" not in body and fragment not in body, url

    # neither log holds the query, chunk text or the answer
    answer = result["output"]["answers"][0]["text"]
    async with app.state.sessionmaker() as session:
        stored = [
            json.dumps([e.message, e.details])
            for e in (await session.execute(select(ExecutionLog))).scalars()
        ]
    logged = [json.dumps(r.__dict__, default=str) for r in caplog.records]
    for line in [*stored, *logged]:
        assert "zebraquery" not in line
        assert long_text[:60] not in line and answer[:60] not in line


async def test_chunk_settings_reach_the_chunks_and_are_not_redone(
    client: httpx.AsyncClient, app: FastAPI, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    graph = linear(chunker={"chunk_size": 200, "overlap": 20})
    pipeline = await create(client, headers, graph, project)
    first = await run(client, headers, worker, pipeline)
    assert first["status"] == "completed", first["node_states"]
    rows = await chunk_rows(app, project)
    assert {(r.chunk_size, r.chunk_overlap) for r in rows} == {(200, 20)}
    assert max(len(r.text) for r in rows) <= 200
    async with app.state.sessionmaker() as session:
        stored = (await session.get_one(Project, uuid.UUID(project))).corpus_config
    assert stored["chunking"]["chunk_size"] == 200
    assert stored["embedding_model"] == "retrivex-hash-384"

    second = await run(client, headers, worker, pipeline)
    (chunked,), (embedded,) = outputs(second, "chunker"), outputs(second, "embedder")
    assert chunked["rechunked"] == 0 and chunked["unchanged"] == chunked["documents"]
    assert embedded["embedded_now"] == 0
    assert {r.id for r in await chunk_rows(app, project)} == {r.id for r in rows}


async def test_each_retriever_uses_the_model_of_its_embedder(
    client: httpx.AsyncClient, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    graph = graph_of(
        [
            node("src", "source"),
            node("chk", "chunker", primary="semantic"),
            node("a", "embedder", model="retrivex-hash-768"),
            node("b", "embedder"),
            node("twin", "embedder"),
            node("ret-a", "retriever"),
            node("ret-b", "retriever"),
            node("ret-c", "retriever"),
            node("gen-a", "generator"),
            node("gen-b", "generator"),
            node("gen-c", "generator"),
        ],
        "src>chk",
        "chk>a",
        "chk>b",
        "chk>twin",
        "a>ret-a",
        "b>ret-b",
        "twin>ret-c",
        "ret-a>gen-a",
        "ret-b>gen-b",
        "ret-c>gen-c",
    )
    pipeline = await create(client, headers, graph, project)
    result = await run(client, headers, worker, pipeline)
    assert result["status"] == "completed", result["node_states"]
    states = result["node_states"]
    assert states["ret-a"]["output"]["embedding_model"] == "retrivex-hash-768"
    assert states["ret-b"]["output"]["embedding_model"] == "retrivex-hash-384"
    assert len(result["output"]["answers"]) == 3
    # two embedders of one model take turns: each chunk is embedded once
    chunks = states["chk"]["output"]["chunks"]
    assert (
        states["b"]["output"]["embedded_now"] + states["twin"]["output"]["embedded_now"] == chunks
    )


async def test_listed_documents_are_the_only_ones_retrieved(
    client: httpx.AsyncClient, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    documents = (await client.get(f"{P}/{project}/documents", headers=headers)).json()["items"]
    chosen = documents[0]["id"]
    # the others have chunks too: they are left out by the selection, not for want of an index
    await run(client, headers, worker, await create(client, headers, linear(), project))
    graph = linear(source={"mode": "documents", "document_ids": [chosen]})
    pipeline = await create(client, headers, graph, project)
    result = await run(client, headers, worker, pipeline)
    assert result["status"] == "completed", result["node_states"]
    (source,), (retrieved,) = outputs(result, "source"), outputs(result, "retriever")
    assert source["documents"] == 1
    assert retrieved["results"]
    assert {r["document_id"] for r in retrieved["results"]} == {chosen}


async def test_a_failing_reranker_stops_only_its_branch(
    client: httpx.AsyncClient,
    app: FastAPI,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RerankerFailed("the model did not answer", cause="test")

    monkeypatch.setattr(BM25Reranker, "rerank", broken)
    headers, project = env
    pipeline = await create(client, headers, forked(), project)
    response = await start(client, headers, pipeline)
    await worker.run_until_idle()
    result = await read(client, headers, pipeline, response.json()["run_id"])

    assert result["status"] == "failed"
    assert statuses(result) == {
        "src": "completed",
        "chk": "completed",
        "emb": "completed",
        "ret": "completed",
        "rr": "failed",
        "gen-rr": "skipped",
        "gen": "completed",
    }
    failed = result["node_states"]["rr"]
    assert failed["error"] == {"code": "reranker_failed", "message": "the model did not answer"}
    assert failed["cost_usd"] is None
    assert result["node_states"]["gen-rr"]["blocked_by"] == "rr"
    assert "rr (reranker_failed)" in result["error"]
    assert [a["node_id"] for a in result["output"]["answers"]] == ["gen"]
    assert result["output"]["total_cost_usd"] is None  # part of it is unknown
    job = await job_of(client, headers, response.json()["job_id"])
    assert job["status"] == "failed" and "rr" in job["error"]
    assert await pipeline_status(app, pipeline) == "failed"


# -- cancel, crash, lost lease --------------------------------------------------------------------


async def test_cancel_while_queued(
    client: httpx.AsyncClient, app: FastAPI, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    accepted = (await start(client, headers, pipeline)).json()
    cancelled = await client.post(f"{J}/{accepted['job_id']}/cancel", headers=headers)
    assert cancelled.status_code == 200
    assert await worker.run_until_idle() == 0
    result = await read(client, headers, pipeline, accepted["run_id"])
    assert result["status"] == "cancelled" and result["completed_at"]
    assert set(statuses(result).values()) == {"skipped"}
    assert await pipeline_status(app, pipeline) == "failed"


def hold_generator(monkeypatch: pytest.MonkeyPatch) -> asyncio.Event:
    """Generators never answer; the event says one is running."""
    running = asyncio.Event()

    async def never(*args: Any, **kwargs: Any) -> Any:
        running.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(nodes, "generate_answer", never)
    return running


async def test_cancel_while_running(
    client: httpx.AsyncClient,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers, project = env
    running = hold_generator(monkeypatch)
    pipeline = await create(client, headers, linear(), project)
    accepted = (await start(client, headers, pipeline)).json()
    task = asyncio.create_task(worker.run_one())
    await asyncio.wait_for(running.wait(), 30)
    assert (await client.post(f"{J}/{accepted['job_id']}/cancel", headers=headers)).is_success
    assert await asyncio.wait_for(task, 10) is True

    result = await read(client, headers, pipeline, accepted["run_id"])
    assert result["status"] == "cancelled" and result["error"] == "Cancelled"
    generator = next(s for s in result["node_states"].values() if s["type"] == "generator")
    assert generator["status"] == "failed" and generator["error"]["code"] == "interrupted"
    assert "running" not in statuses(result).values()
    assert result["output"]["total_cost_usd"] is None
    assert (await job_of(client, headers, accepted["job_id"]))["status"] == "cancelled"


async def test_a_run_whose_worker_is_stopped_goes_on_from_its_finished_nodes(
    client: httpx.AsyncClient,
    app: FastAPI,
    settings: Settings,
    worker: Worker,
    env: tuple[Headers, str],
) -> None:
    """A restart of the worker (`docker stop`) does not fail the run or repeat paid nodes."""
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    accepted = (await start(client, headers, pipeline)).json()
    with pytest.MonkeyPatch.context() as patch:
        running = hold_generator(patch)
        stopped = Worker(app.state.sessionmaker, settings, handlers=worker.handlers)
        stopped.start(1)
        await asyncio.wait_for(running.wait(), 30)
        await asyncio.wait_for(stopped.stop(), 30)
    job = await job_of(client, headers, accepted["job_id"])
    assert (job["status"], job["error"]) == ("queued", None)
    before = await read(client, headers, pipeline, accepted["run_id"])
    assert before["status"] == "running"
    done = {i: s for i, s in before["node_states"].items() if s["status"] == "completed"}
    assert done

    await worker.run_until_idle()
    after = await read(client, headers, pipeline, accepted["run_id"])
    assert after["status"] == "completed", after["error"]
    assert set(statuses(after).values()) == {"completed"}
    # Not run again: a node that is carries the time of its new start.
    assert {i: after["node_states"][i]["started_at"] for i in done} == {
        i: s["started_at"] for i, s in done.items()
    }


async def test_a_run_whose_worker_dies_fails_and_the_old_claim_writes_nothing(
    client: httpx.AsyncClient, app: FastAPI, settings: Settings, worker: Worker, env: Any
) -> None:
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    accepted = (await start(client, headers, pipeline)).json()
    run_id = uuid.UUID(accepted["run_id"])
    async with app.state.sessionmaker() as session:
        job = await queue.claim(session, "dead-claim")
        assert job is not None
        row = await session.get_one(PipelineRun, run_id)
        states = dict(row.node_states)
        first = next(i for i, s in states.items() if s["type"] == "source")
        states[first] = {**states[first], "status": "running"}
        row.node_states, row.status = states, "running"
        job.heartbeat_at = datetime.now(UTC) - timedelta(minutes=2)
        await session.commit()
    await worker.requeue_stale()

    result = await read(client, headers, pipeline, accepted["run_id"])
    assert result["status"] == "failed" and "stopped before the run finished" in result["error"]
    assert result["node_states"][first]["status"] == "failed"
    assert result["node_states"][first]["error"]["code"] == "interrupted"
    assert set(statuses(result).values()) == {"failed", "skipped"}
    assert result["logs"][-1]["message"] == "Pipeline run failed"

    context = JobContext(
        job_id=job.id,
        owner_id=job.owner_id,
        kind=job.kind,
        payload=dict(job.payload),
        attempt=1,
        lease="dead-claim",
        sessionmaker=app.state.sessionmaker,
        settings=settings,
    )
    graph = linear_graph(reranker=False)
    async with app.state.sessionmaker() as session:
        row = await session.get_one(PipelineRun, run_id)
    store = pipeline_service.DbRunStore(context, row, graph)
    with pytest.raises(JobCancelledError):
        await store.save({}, first, {"value": "late"})
    with pytest.raises(JobCancelledError):
        await pipeline_service.run_pipeline(context)
    assert (await read(client, headers, pipeline, accepted["run_id"])) == result


async def test_deleting_the_project_cancels_its_run(
    client: httpx.AsyncClient, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    accepted = (await start(client, headers, pipeline)).json()
    assert (await client.delete(f"{P}/{project}", headers=headers)).is_success
    assert await worker.run_until_idle() == 0
    result = await read(client, headers, pipeline, accepted["run_id"])
    assert result["status"] == "cancelled" and result["project_id"] is None


async def test_an_edit_during_a_run_does_not_reach_it(
    client: httpx.AsyncClient, app: FastAPI, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    accepted = (await start(client, headers, pipeline)).json()
    edited = await client.patch(
        f"{L}/{pipeline}", json=linear(retriever={"top_k": 1}), headers=headers
    )
    assert edited.json()["version"] == 2
    await worker.run_until_idle()
    result = await read(client, headers, pipeline, accepted["run_id"])
    assert result["version"] == 1 and len(outputs(result, "retriever")[0]["results"]) == 5
    assert await pipeline_status(app, pipeline) == "draft"  # the run says nothing of version 2


# -- refusals -------------------------------------------------------------------------------------


async def run_count(app: FastAPI) -> tuple[int, int]:
    async with app.state.sessionmaker() as session:
        runs = await session.execute(select(func.count()).select_from(PipelineRun))
        jobs = await session.execute(
            select(func.count()).select_from(Job).where(Job.kind == "pipeline.run")
        )
    return runs.scalar_one(), jobs.scalar_one()


def reason(response: httpx.Response) -> tuple[int, str | None]:
    return response.status_code, response.json()["error"]["details"].get("reason")


async def test_a_run_that_cannot_start_is_refused(
    client: httpx.AsyncClient, app: FastAPI, env: tuple[Headers, str]
) -> None:
    headers, project = env
    broken = await create(client, headers, graph_of([node("src", "source")]), project)
    response = await start(client, headers, broken)
    assert reason(response) == (400, "invalid_pipeline")
    assert response.json()["error"]["details"]["errors"][0]["code"] == "missing_node"

    loose = await create(client, headers, linear(), None)
    response = await start(client, headers, loose)
    assert reason(response) == (400, "invalid_pipeline")
    codes = [e["code"] for e in response.json()["error"]["details"]["errors"]]
    assert codes == ["project_required"]

    pipeline = await create(client, headers, linear(), project)
    for body in ({}, {"query": "  "}):
        response = await client.post(f"{L}/{pipeline}/runs", json=body, headers=headers)
        assert reason(response) == (400, "query_required")
    for body in ({"query": "x" * 2001}, {"query": "a\u0000b"}, {"query": "q", "extra": 1}):
        response = await client.post(f"{L}/{pipeline}/runs", json=body, headers=headers)
        assert response.status_code == 422, body
    assert await run_count(app) == (0, 0)
    assert await pipeline_status(app, pipeline) == "draft"


async def test_another_users_things_are_not_found(
    client: httpx.AsyncClient, app: FastAPI, signup, worker: Worker, env: tuple[Headers, str]
) -> None:  # type: ignore[no-untyped-def]
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    accepted = (await start(client, headers, pipeline)).json()
    other = await signup("b@example.com")
    for url in (f"{L}/{pipeline}/runs", f"{L}/{pipeline}/runs/{accepted['run_id']}"):
        assert (await client.get(url, headers=other)).status_code == 404
    assert (await start(client, other, pipeline)).status_code == 404
    theirs = await create(client, other, linear(), None)
    assert (await start(client, other, theirs, project_id=project)).status_code == 404
    url = f"{L}/{theirs}/runs/{accepted['run_id']}"
    assert (await client.get(url, headers=other)).status_code == 404
    assert (await client.post(f"{J}/{accepted['job_id']}/cancel", headers=other)).status_code == 404
    # a run of another pipeline of the same user is not this pipeline's either
    second = await create(client, headers, linear(), project)
    url = f"{L}/{second}/runs/{accepted['run_id']}"
    assert (await client.get(url, headers=headers)).status_code == 404
    assert (await client.get(f"{L}/{pipeline}/runs")).status_code == 401
    assert (await run_count(app))[0] == 1


async def test_listed_documents_of_another_user_are_refused(
    client: httpx.AsyncClient, signup, worker: Worker, env: tuple[Headers, str]
) -> None:  # type: ignore[no-untyped-def]
    headers, project = env
    other = await signup("b@example.com")
    documents = (await client.get(f"{P}/{project}/documents", headers=headers)).json()["items"]
    theirs = await make_project(client, other, worker, chunk=False)
    graph = linear(source={"mode": "documents", "document_ids": [documents[0]["id"]]})
    pipeline = await create(client, other, graph, theirs)
    response = await start(client, other, pipeline)
    assert reason(response) == (400, "invalid_pipeline")
    codes = [e["code"] for e in response.json()["error"]["details"]["errors"]]
    assert codes == ["document_not_in_project"]


async def test_a_run_of_a_version_that_is_not_stored_any_more_is_not_started(
    client: httpx.AsyncClient, app: FastAPI, env: tuple[Headers, str]
) -> None:
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    changed = await client.patch(
        f"{L}/{pipeline}", json=linear(chunker={"chunk_size": 999}), headers=headers
    )
    assert changed.json()["version"] == 2
    before = await run_count(app)

    response = await start(client, headers, pipeline, expected_version=1)
    assert reason(response) == (409, "version_changed")
    assert response.json()["error"]["details"]["current_version"] == 2
    assert await run_count(app) == before
    assert await pipeline_status(app, pipeline) == "draft"

    assert (await start(client, headers, pipeline, expected_version=2)).status_code == 202


async def test_one_run_at_a_time(
    client: httpx.AsyncClient, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    other = await create(client, headers, linear(), project)
    elsewhere = await make_project(client, headers, worker, chunk=False)
    assert (await start(client, headers, pipeline)).status_code == 202

    assert reason(await start(client, headers, other)) == (409, "index_busy")
    chunk = await client.post(f"{P}/{project}/chunk", json={}, headers=headers)
    assert reason(chunk) == (409, "index_busy")
    response = await start(client, headers, pipeline, project_id=elsewhere)
    assert reason(response) == (409, "run_active")

    await worker.run_until_idle()
    assert (await start(client, headers, other)).status_code == 202


# -- paid models ----------------------------------------------------------------------------------


async def test_every_paid_call_is_counted_against_the_owner(
    client: httpx.AsyncClient,
    app: FastAPI,
    worker: Worker,
    user_id_of,  # type: ignore[no-untyped-def]
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = PaidStub()
    monkeypatch.setattr(nodes, "get_llm", lambda settings: stub)
    headers, project = env
    pipeline = await create(client, headers, forked(), project)
    result = await run(client, headers, worker, pipeline)
    assert result["status"] == "completed", result["node_states"]
    assert stub.calls == 2
    assert await app.state.usage.used(uuid.UUID(await user_id_of(headers))) == 2


async def test_the_daily_cap_fails_only_the_node_that_hits_it(
    client: httpx.AsyncClient,
    app: FastAPI,
    settings: Settings,
    user_id_of,  # type: ignore[no-untyped-def]
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = PaidStub()
    monkeypatch.setattr(nodes, "get_llm", lambda settings: stub)
    headers, project = env
    capped = make_worker(app, settings.model_copy(update={"daily_model_call_cap": 1}))
    pipeline = await create(client, headers, forked(), project)
    result = await run(client, headers, capped, pipeline)
    generators = [s for s in result["node_states"].values() if s["type"] == "generator"]
    assert sorted(s["status"] for s in generators) == ["completed", "failed"]
    failed = next(s for s in generators if s["status"] == "failed")
    assert failed["error"]["code"] == "daily_model_call_cap"
    assert stub.calls == 1 == await app.state.usage.used(uuid.UUID(await user_id_of(headers)))
    assert result["status"] == "failed"


async def test_a_run_that_cannot_fit_the_cap_is_not_queued(
    database_url: str, tmp_path: Path, client: httpx.AsyncClient, env: tuple[Headers, str]
) -> None:
    headers, project = env
    pipeline = await create(client, headers, forked(), project)
    paid = create_app(
        Settings(
            database_url=database_url,
            environment="test",
            llm_provider="openai_compat",
            llm_base_url="http://llm.invalid/v1",
            daily_model_call_cap=1,
        )
    )
    try:
        transport = httpx.ASGITransport(app=paid)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            response = await start(http, headers, pipeline)
        assert reason(response) == (400, "request_too_large_for_limit")
        assert await run_count(paid) == (0, 0)
    finally:
        await paid.state.engine.dispose()


class Flaky(PaidStub):
    """Writes the context of every chunk but the first; answers carry no price."""

    async def _complete(self, messages: list[Message], **kwargs: Any) -> RawCompletion:
        completion = await super()._complete(messages, **kwargs)
        if kwargs["task"] is LLMTask.CONTEXTUALIZE_CHUNK and self.calls == 1:
            raise ProviderError("no context", provider=self.provider)
        if kwargs["task"] is LLMTask.ANSWER:
            return RawCompletion(
                text="It takes five days [1].",
                model="stub",
                usage=completion.usage,
                cost_usd=None,
            )
        return completion


async def test_partial_contexts_and_unknown_costs_are_said(
    client: httpx.AsyncClient,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stub = Flaky()
    monkeypatch.setattr(nodes, "get_llm", lambda settings: stub)
    headers, project = env
    graph = linear(chunker={"primary": "contextual", "chunk_size": 2000, "overlap": 0})
    pipeline = await create(client, headers, graph, project)
    result = await run(client, headers, worker, pipeline)
    assert result["status"] == "completed", result["node_states"]
    by_type = {s["type"]: s for s in result["node_states"].values()}
    chunker = by_type["chunker"]
    assert chunker["output"]["status"] == "partial"
    assert chunker["output"]["context_failures"] == 1 and chunker["output"]["notes"]
    assert chunker["cost_usd"] is None  # the failed call may have been billed
    assert by_type["generator"]["cost_usd"] is None
    assert result["output"]["total_cost_usd"] is None and result["total_cost_usd"] is None


# -- progress -------------------------------------------------------------------------------------


async def test_progress_events_follow_the_nodes(
    client: httpx.AsyncClient,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = nodes.execute
    started = asyncio.Event()

    async def slow(*args: Any) -> Any:
        started.set()
        await asyncio.sleep(0.2)
        return await original(*args)

    monkeypatch.setattr(nodes, "execute", slow)
    monkeypatch.setattr(job_routes, "EVENT_POLL_SECONDS", 0.02)
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    accepted = (await start(client, headers, pipeline)).json()
    task = asyncio.create_task(worker.run_one())
    await asyncio.wait_for(started.wait(), 30)
    response = await client.get(f"{J}/{accepted['job_id']}/events", headers=headers)
    await asyncio.wait_for(task, 30)

    frames = [f.splitlines() for f in response.text.strip().split("\n\n")]
    events = [
        (f[0].removeprefix("event: "), json.loads(f[1].removeprefix("data: "))) for f in frames
    ]
    assert events[-1][0] == "completed"
    messages = [data["message"] for name, data in events if name == "progress"]
    # a node is "running" for as long as it takes; "done" lasts only until the next one starts
    assert "Retriever: running (4/6)" in messages and "Generator: running (5/6)" in messages
    progress = [data["progress"] for name, data in events if name == "progress"]
    assert progress == sorted(progress)
