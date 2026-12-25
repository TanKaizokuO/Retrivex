"""What a run leaves behind: the project's search, stored text, answer status and indexes
(review A10-3, A10-4, A10-6 to A10-9).

covers: F-PIP-03, F-PIP-09, F-QRY-01, F-RET-09
"""

import asyncio
import json
import uuid
from typing import Any

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine
from tests.evalkit import P
from tests.integration.conftest import BACKEND_DIR
from tests.integration.test_model_budget import PaidStub
from tests.integration.test_pipeline_runs import (
    QUERY,
    Headers,
    J,
    L,
    app,
    create,
    env,
    linear,
    outputs,
    read,
    run,
    settings,
    worker,
)

from retrivex.db.models.pipeline import PipelineRun
from retrivex.db.models.project import Project
from retrivex.jobs.worker import Worker
from retrivex.pipeline import nodes
from retrivex.providers.embeddings.hash import HashEmbedder
from retrivex.providers.errors import ProviderError
from retrivex.providers.llm.base import LLMTask, Message, RawCompletion, Usage

__all__ = ["app", "env", "settings", "worker"]  # fixtures

OLD = "retrivex-hash-384"
NEW = "retrivex-hash-768"


def break_model(monkeypatch: pytest.MonkeyPatch, model: str) -> Any:
    """Every document embedding with `model` fails until the returned function is called."""
    real = HashEmbedder.embed_documents

    async def broken(self: HashEmbedder, texts: list[str]) -> list[list[float]]:
        if self.model_id == model:
            raise ProviderError("down", provider="retrivex", reason="server_error")
        return await real(self, texts)

    monkeypatch.setattr(HashEmbedder, "embed_documents", broken)
    return lambda: monkeypatch.setattr(HashEmbedder, "embed_documents", real)


async def index(
    client: httpx.AsyncClient,
    headers: Headers,
    worker: Worker,
    project: str,
    model: str = OLD,
    **config: Any,
) -> dict[str, Any]:
    """A chunk run; its job."""
    body = {"embedding_model": model, "config": {"chunk_size": 512, "overlap": 50, **config}}
    response = await client.post(f"{P}/{project}/chunk", json=body, headers=headers)
    assert response.status_code == 202, response.text
    await worker.run_until_idle()
    found = await client.get(f"{J}/{response.json()['job_id']}", headers=headers)
    return dict(found.json())


async def search(
    client: httpx.AsyncClient, headers: Headers, project: str, method: str = "semantic", **body: Any
) -> dict[str, Any]:
    payload = {"query": QUERY, "method": method, "top_k": 50, **body}
    response = await client.post(f"{P}/{project}/query", json=payload, headers=headers)
    assert response.status_code == 200, response.text
    return dict(response.json())


async def stored_model(app: FastAPI, project: str) -> str | None:
    async with app.state.sessionmaker() as session:
        row = await session.get_one(Project, uuid.UUID(project))
        return row.corpus_config.get("embedding_model")  # type: ignore[no-any-return]


def assert_unembedded(body: dict[str, Any], model: str) -> None:
    assert body["status"] == "degraded", body["notes"]
    assert any("no vector" in note and model in note for note in body["notes"]), body["notes"]


# -- A10-3: the model changes only once every chunk has a vector of it -----------------------------


async def test_a_failed_embedder_leaves_the_earlier_search_unchanged(
    client: httpx.AsyncClient,
    app: FastAPI,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers, project = env
    await index(client, headers, worker, project)
    before = await search(client, headers, project)
    assert before["status"] == "ok" and before["results"]
    repair = break_model(monkeypatch, NEW)
    pipeline = await create(client, headers, linear(embedder={"model": NEW}), project)
    failed = await run(client, headers, worker, pipeline)
    assert failed["status"] == "failed"

    assert await stored_model(app, project) == OLD
    after = await search(client, headers, project)
    assert after["status"] == "ok" and after["embedding"]["model"] == OLD
    assert [r["chunk_id"] for r in after["results"]] == [r["chunk_id"] for r in before["results"]]

    repair()
    response = await client.post(f"{L}/{pipeline}/runs/{failed['id']}/resume", headers=headers)
    assert response.status_code == 202, response.text
    await worker.run_until_idle()
    assert (await read(client, headers, pipeline, failed["id"]))["status"] == "completed"
    assert await stored_model(app, project) == NEW
    switched = await search(client, headers, project)
    assert switched["status"] == "ok" and len(switched["results"]) == len(before["results"])


async def test_a_run_that_changes_chunking_and_model_and_fails_says_so_in_search(
    client: httpx.AsyncClient,
    app: FastAPI,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers, project = env
    await index(client, headers, worker, project)
    break_model(monkeypatch, NEW)
    graph = linear(chunker={"chunk_size": 300}, embedder={"model": NEW})
    pipeline = await create(client, headers, graph, project)
    assert (await run(client, headers, worker, pipeline))["status"] == "failed"

    async with app.state.sessionmaker() as session:
        config = (await session.get_one(Project, uuid.UUID(project))).corpus_config
    assert config["embedding_model"] == OLD and config["chunking"]["chunk_size"] == 300
    assert_unembedded(await search(client, headers, project), OLD)
    hybrid = await search(client, headers, project, "hybrid")
    assert hybrid["results"]
    assert_unembedded(hybrid, OLD)
    keyword = await search(client, headers, project, "keyword")
    assert keyword["status"] == "ok"  # no vector is used


async def test_a_failed_chunk_run_keeps_the_old_model(
    client: httpx.AsyncClient,
    app: FastAPI,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers, project = env
    await index(client, headers, worker, project)
    before = await search(client, headers, project)
    repair = break_model(monkeypatch, NEW)
    job = await index(client, headers, worker, project, NEW)
    assert job["result"]["status"] == "partial"
    assert await stored_model(app, project) == OLD
    after = await search(client, headers, project)
    assert after["status"] == "ok"
    assert [r["chunk_id"] for r in after["results"]] == [r["chunk_id"] for r in before["results"]]
    repair()
    assert (await index(client, headers, worker, project, NEW))["result"]["is_complete"]
    assert await stored_model(app, project) == NEW


# -- A10-4: a run on listed documents keeps them searchable ---------------------------------------


async def test_listed_documents_stay_searchable_with_the_projects_model(
    client: httpx.AsyncClient, app: FastAPI, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    await index(client, headers, worker, project)
    documents = (await client.get(f"{P}/{project}/documents", headers=headers)).json()["items"]
    listed = documents[0]["id"]
    before = await search(client, headers, project)
    assert listed in {r["document_id"] for r in before["results"]}

    graph = linear(
        source={"mode": "documents", "document_ids": [listed]},
        chunker={"chunk_size": 300},
        embedder={"model": NEW},
    )
    checked = await client.post(
        f"{L}/validate",
        json={"nodes": graph["nodes"], "edges": graph["edges"], "project_id": project},
        headers=headers,
    )
    (warning,) = [w for w in checked.json()["warnings"] if w["code"] == "replaces_project_chunks"]
    assert OLD in warning["message"]

    pipeline = await create(client, headers, graph, project)
    result = await run(client, headers, worker, pipeline)
    assert result["status"] == "completed", result["node_states"]
    (chunked,) = outputs(result, "chunker")
    assert chunked["project_model"] == {"model": OLD, "embedded_now": chunked["chunks"]}
    assert await stored_model(app, project) == OLD
    after = await search(client, headers, project)
    assert after["status"] == "ok", after["notes"]
    assert listed in {r["document_id"] for r in after["results"]}


# -- A10-6: stored text ---------------------------------------------------------------------------


async def test_a_completed_run_keeps_no_checkpoints(
    client: httpx.AsyncClient, app: FastAPI, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    result = await run(client, headers, worker, pipeline)
    assert result["status"] == "completed"
    async with app.state.sessionmaker() as session:
        kept = await session.scalar(
            select(PipelineRun.checkpoints).where(PipelineRun.id == uuid.UUID(result["id"]))
        )
    assert kept == {}


async def corpus_sentences(app: FastAPI, project: str) -> list[str]:
    async with app.state.sessionmaker() as session:
        rows = await session.execute(
            text("SELECT extracted_text FROM documents WHERE project_id = :p"),
            {"p": uuid.UUID(project)},
        )
        words = [" ".join(row[0].split()) for row in rows]
    return [t[i : i + 40] for t in words for i in range(0, max(len(t) - 40, 1), 200)]


async def stored_text(app: FastAPI) -> str:
    """Every column of every run, log and execute job, as one JSON-unescaped string."""
    async with app.state.sessionmaker() as session:
        rows = await session.execute(
            text(
                "SELECT to_jsonb(r) FROM pipeline_runs r UNION ALL "
                "SELECT to_jsonb(l) FROM execution_logs l UNION ALL "
                "SELECT to_jsonb(j) FROM jobs j WHERE j.kind LIKE 'pipeline.%'"
            )
        )
        dumped = json.dumps([row[0] for row in rows], ensure_ascii=False)
    return " ".join(dumped.replace("\\n", " ").split())


async def test_deleting_a_project_leaves_no_text_of_it_in_its_runs(
    client: httpx.AsyncClient,
    app: FastAPI,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers, project = env
    pipeline = await create(client, headers, linear(reranker={}), project)
    done = await run(client, headers, worker, pipeline)
    assert done["status"] == "completed"
    graph = linear()
    executed = await client.post(
        "/api/v1/pipeline/execute",
        json={
            "nodes": graph["nodes"],
            "edges": graph["edges"],
            "project_id": project,
            "config": {"query": QUERY},
        },
        headers=headers,
    )
    assert executed.status_code == 202, executed.text
    await worker.run_until_idle()
    monkeypatch.setattr(nodes, "get_llm", lambda settings: Failing(LLMTask.ANSWER))
    failed = await run(client, headers, worker, pipeline)
    assert failed["status"] == "failed"  # keeps its checkpoints: it can be resumed

    sentences = await corpus_sentences(app, project)
    held = await stored_text(app)
    assert any(s in held for s in sentences)  # the check below can see it

    assert (await client.delete(f"{P}/{project}", headers=headers)).status_code == 200
    held = await stored_text(app)
    assert [s for s in sentences if s in held] == []
    for result in (done, failed):
        kept = await read(client, headers, pipeline, result["id"])
        assert kept["status"] == result["status"] and kept["project_id"] is None
    job = (await client.get(f"{J}/{executed.json()['job_id']}", headers=headers)).json()
    assert job["status"] == "completed" and job["result"] is None


# -- A10-7: an answer says when its inputs fell back ----------------------------------------------


class Failing(PaidStub):
    """Answers, except for the `broken` task."""

    def __init__(self, broken: LLMTask) -> None:
        super().__init__()
        self.broken = broken

    async def _complete(self, messages: list[Message], **kwargs: Any) -> RawCompletion:
        if kwargs["task"] is self.broken:
            raise ProviderError("down", provider="x", reason="server_error")
        return RawCompletion(text="Five days [1].", model="stub", usage=Usage(1, 1), cost_usd=0.0)


async def test_an_answer_from_a_fallen_back_retriever_is_partial(
    client: httpx.AsyncClient,
    worker: Worker,
    env: tuple[Headers, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers, project = env
    plain = await create(client, headers, linear(), project)
    healthy = await run(client, headers, worker, plain)
    (answer,) = healthy["output"]["answers"]
    assert (answer["status"], answer["notes"]) == ("ok", [])
    assert (healthy["output"]["status"], healthy["output"]["notes"]) == ("ok", [])

    monkeypatch.setattr(nodes, "get_llm", lambda settings: Failing(LLMTask.HYDE))
    pipeline = await create(client, headers, linear(retriever={"augmentation": "hyde"}), project)
    result = await run(client, headers, worker, pipeline)
    assert result["status"] == "completed"
    (answer,) = result["output"]["answers"]
    assert answer["status"] == "partial" and answer["text"]
    assert any("retriever-1: augmentation failed" in note for note in answer["notes"])
    assert result["output"]["status"] == "partial"
    assert result["output"]["notes"] == answer["notes"]


# -- A10-8: dates ---------------------------------------------------------------------------------


async def test_a_day_in_date_before_includes_that_day(
    client: httpx.AsyncClient, app: FastAPI, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    await index(client, headers, worker, project)
    async with app.state.sessionmaker() as session:
        await session.execute(
            text(
                "UPDATE chunks SET metadata = coalesce(metadata, '{}'::jsonb) || "
                '\'{"date": "2026-12-25T09:00:00Z"}\'::jsonb'
            )
        )
        await session.commit()
    every = len((await search(client, headers, project))["results"])
    for filters, expected in (
        ({"date_before": "2026-12-25"}, every),
        ({"date_after": "2026-12-25", "date_before": "2026-12-25"}, every),
        ({"date_before": "2026-12-24"}, 0),
        ({"date_after": "2026-12-26"}, 0),
        ({"date_before": "2026-12-25T08:00:00Z"}, 0),
    ):
        found = await search(client, headers, project, filters=filters)
        assert len(found["results"]) == expected, filters
    for value in ("zzzz", "2026", "2026-13-01", "25/12/2026"):
        response = await client.post(
            f"{P}/{project}/query",
            json={"query": QUERY, "filters": {"date_after": value}},
            headers=headers,
        )
        assert response.status_code == 422, value


# -- A10-9 and the clean-up of existing rows: migration 0011 --------------------------------------


def alembic(database_url: str) -> Config:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "src/retrivex/db/migrations"))
    config.attributes["sqlalchemy_url"] = database_url
    return config


async def version_indexes(database_url: str) -> set[str]:
    """Tables with an index that starts with `pipeline_version_id`."""
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT tablename FROM pg_indexes WHERE schemaname = 'public' "
                    "AND indexdef LIKE '%(pipeline_version_id)%'"
                )
            )
            return {row[0] for row in rows}
    finally:
        await engine.dispose()


def test_the_version_foreign_keys_are_indexed_and_0011_downgrades(database_url: str) -> None:
    config = alembic(database_url)
    ours = {"pipeline_runs", "execution_logs"}
    assert ours <= asyncio.run(version_indexes(database_url))
    try:
        command.downgrade(config, "0010")
        assert not ours & asyncio.run(version_indexes(database_url))
    finally:
        command.upgrade(config, "head")
    assert ours <= asyncio.run(version_indexes(database_url))


async def test_migration_0011_clears_the_text_of_existing_runs(
    client: httpx.AsyncClient,
    app: FastAPI,
    worker: Worker,
    env: tuple[Headers, str],
    database_url: str,
) -> None:
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    done = await run(client, headers, worker, pipeline)
    sentences = await corpus_sentences(app, project)
    config = alembic(database_url)
    # As the old code left them: checkpoints on a completed run, and a deleted project whose run
    # and execute job kept their text.
    async with app.state.sessionmaker() as session:
        await session.execute(
            text(
                "UPDATE pipeline_runs SET checkpoints = jsonb_build_object('t', CAST(:t AS text))"
            ),
            {"t": sentences[0]},
        )
        await session.commit()
    await asyncio.to_thread(command.downgrade, config, "0010")
    try:
        await asyncio.to_thread(command.upgrade, config, "head")
        async with app.state.sessionmaker() as session:
            assert await session.scalar(text("SELECT checkpoints FROM pipeline_runs")) == {}
        kept = await read(client, headers, pipeline, done["id"])
        assert kept["output"] == done["output"]  # its project exists: the previews stay

        async with app.state.sessionmaker() as session:
            await session.execute(
                text(
                    "INSERT INTO jobs (id, owner_id, kind, status, payload, result) "
                    "SELECT gen_random_uuid(), owner_id, 'pipeline.execute', 'completed', "
                    "jsonb_build_object('project_id', project_id), output FROM pipeline_runs"
                )
            )
            await session.execute(text("DELETE FROM projects"))
            await session.commit()
        held = await stored_text(app)
        assert any(s in held for s in sentences)
        await asyncio.to_thread(command.downgrade, config, "0010")
        await asyncio.to_thread(command.upgrade, config, "head")
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
    held = await stored_text(app)
    assert [s for s in sentences if s in held] == []
