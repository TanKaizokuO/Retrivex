"""Size caps on graphs and their free-form values, and what listings load (review A10-1, A10-5).

covers: F-PIP-08, F-PRE-03
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event, func, select, update
from tests.integration.test_pipeline_runs import (
    QUERY,
    Headers,
    J,
    L,
    app,
    create,
    env,
    linear,
    settings,
    start,
    worker,
)
from tests.integration.test_presets_api import API as PRESETS
from tests.integration.test_presets_api import admin, apply, seed

from retrivex.db.models.job import Job
from retrivex.db.models.pipeline import Pipeline
from retrivex.jobs.worker import Worker

__all__ = ["admin", "app", "env", "settings", "worker"]  # fixtures

EXECUTE = "/api/v1/pipeline/execute"
EIGHT_KB = "8192"
WHOLE = "262144"


def big(kind: str) -> dict[str, Any]:
    """9 KB of free-form value in `filters.metadata` or `parameters`."""
    value = {"a": "x" * 9000}
    if kind == "metadata":
        return linear(retriever={"filters": {"metadata": value}})
    return linear(reranker={"parameters": value})


def heavy() -> dict[str, Any]:
    """About 320 KB, every value within its own limit."""
    graph = linear()
    rows = [{"id": "hybrid"}] + [
        {"id": f"t{i}", "enabled": False, "reasoning": "r" * 2000} for i in range(19)
    ]
    retriever = next(n for n in graph["nodes"] if n["type"] == "retriever")
    retriever["config"]["techniques"] = rows
    for index in range(2, 10):
        graph["nodes"].append({**retriever, "id": f"retriever-{index}"})
        graph["edges"].append({"source": "embedder-1", "target": f"retriever-{index}"})
    return graph


def assert_refused(response: httpx.Response, *words: str) -> None:
    assert response.status_code == 422, (response.status_code, response.text[:500])
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert len(response.content) < 5000
    for word in words:
        assert word in response.text, (word, response.text[:500])


@pytest.mark.parametrize(
    ("kind", "field"), [("metadata", "filters.metadata"), ("parameters", "parameters")]
)
async def test_free_form_values_are_capped_on_every_route(
    client: httpx.AsyncClient, env: tuple[Headers, str], kind: str, field: str
) -> None:
    headers, project = env
    graph = big(kind)
    pipeline = await create(client, headers, linear(), project)
    loose = {"nodes": graph["nodes"], "edges": graph["edges"]}
    for response in (
        await client.post(L, json={"name": "x", **graph}, headers=headers),
        await client.patch(f"{L}/{pipeline}", json=loose, headers=headers),
        await client.post(f"{L}/validate", json=loose, headers=headers),
        await client.post(
            EXECUTE,
            json={**loose, "project_id": project, "config": {"query": QUERY}},
            headers=headers,
        ),
    ):
        assert_refused(response, field, EIGHT_KB)
    listed = (await client.get(L, headers=headers)).json()
    assert [p["version"] for p in listed["items"]] == [1]


async def test_the_whole_graph_is_capped_on_every_route(
    client: httpx.AsyncClient, env: tuple[Headers, str]
) -> None:
    headers, project = env
    graph = heavy()
    pipeline = await create(client, headers, linear(), project)
    loose = {"nodes": graph["nodes"], "edges": graph["edges"]}
    junk = {"nodes": [], "edges": [], "settings": {"junk": "x" * 300_000}}
    for response in (
        await client.post(L, json={"name": "x", **graph}, headers=headers),
        await client.patch(f"{L}/{pipeline}", json=loose, headers=headers),
        await client.post(f"{L}/validate", json=loose, headers=headers),
        await client.post(f"{L}/validate", json=junk, headers=headers),
        await client.post(
            EXECUTE,
            json={**loose, "project_id": project, "config": {"query": QUERY}},
            headers=headers,
        ),
    ):
        assert_refused(response, WHOLE)


async def test_presets_and_pipeline_test_have_the_same_caps(
    client: httpx.AsyncClient, app: FastAPI, env: tuple[Headers, str], admin: Headers
) -> None:
    headers, project = env
    await seed(app)
    preset = (await client.get(f"{PRESETS}/default", headers=headers)).json()
    for kind, field in (("metadata", "filters.metadata"), ("parameters", "parameters")):
        configuration = preset["configuration"]
        override = {**configuration}
        if kind == "metadata":
            filters = {"metadata": {"a": "x" * 9000}}
            override["retriever"] = {**configuration["retriever"], "filters": filters}
        else:
            override["reranker"] = {"primary": "bm25", "parameters": {"a": "x" * 9000}}
        applied = await apply(client, headers, "default", config_override=override)
        assert_refused(applied, field, EIGHT_KB)
        edited = await client.patch(
            f"{PRESETS}/default", json={"configuration": override}, headers=admin
        )
        assert_refused(edited, field, EIGHT_KB)

        config = (
            {"retrieval": {"filters": {"metadata": {"a": "x" * 9000}}}}
            if kind == "metadata"
            else {"rerank": {"method": "bm25", "parameters": {"a": "x" * 9000}}}
        )
        tested = await client.post(
            f"/api/v1/projects/{project}/pipeline-test",
            json={"query": QUERY, "config": config},
            headers=headers,
        )
        assert_refused(tested, field, EIGHT_KB)
    assert (await client.get(L, headers=headers)).json()["total"] == 0


async def test_descriptions_are_capped(client: httpx.AsyncClient, env: tuple[Headers, str]) -> None:
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    long = "d" * 2001
    for response in (
        await client.post(L, json={"name": "x", "description": long, **linear()}, headers=headers),
        await client.patch(f"{L}/{pipeline}", json={"description": long}, headers=headers),
    ):
        assert_refused(response, "description", "2000")
    allowed = await client.patch(f"{L}/{pipeline}", json={"description": long[1:]}, headers=headers)
    assert allowed.status_code == 200, allowed.text


async def test_a_graph_stored_above_the_limits_is_read_and_deleted_but_not_run(
    client: httpx.AsyncClient, app: FastAPI, env: tuple[Headers, str]
) -> None:
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    async with app.state.sessionmaker() as session:
        await session.execute(
            update(Pipeline)
            .where(Pipeline.id == uuid.UUID(pipeline))
            .values(nodes=big("metadata")["nodes"])
        )
        await session.commit()
    url = f"{L}/{pipeline}"
    assert (await client.get(url, headers=headers)).status_code == 200
    assert (await client.get(L, headers=headers)).status_code == 200
    assert_refused(await start(client, headers, pipeline), "filters.metadata", EIGHT_KB)
    node_run = await client.post(
        f"{url}/nodes/retriever-1/run", json={"query": QUERY}, headers=headers
    )
    assert_refused(node_run, "filters.metadata", EIGHT_KB)
    changed = await client.patch(url, json={"settings": {"queries_per_month": 5}}, headers=headers)
    assert_refused(changed, "filters.metadata", EIGHT_KB)
    renamed = await client.patch(url, json={"name": "still mine"}, headers=headers)
    assert renamed.status_code == 200, renamed.text
    replaced = linear()
    fixed = await client.patch(
        url, json={"nodes": replaced["nodes"], "edges": replaced["edges"]}, headers=headers
    )
    assert fixed.status_code == 200, fixed.text
    assert (await client.delete(url, headers=headers)).status_code == 200


# -- listings (A10-5) ------------------------------------------------------------------------------


@contextmanager
def statements(app: FastAPI) -> Iterator[list[str]]:
    """The SQL the app sends while the block runs."""
    engine = app.state.engine.sync_engine
    seen: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *rest: Any) -> None:
        seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


async def test_pipeline_and_version_lists_count_nodes_without_loading_graphs(
    client: httpx.AsyncClient, app: FastAPI, env: tuple[Headers, str]
) -> None:
    headers, project = env
    pipeline = await create(client, headers, linear(), project)
    with statements(app) as seen:
        listed = (await client.get(L, headers=headers)).json()
        versions = (await client.get(f"{L}/{pipeline}/versions", headers=headers)).json()
    assert [p["node_count"] for p in listed["items"]] == [6]
    assert [v["node_count"] for v in versions["items"]] == [6]
    for statement in seen:
        columns = statement.split(" FROM ")[0].replace("\n", " ")
        for name in ("pipelines.nodes", "pipelines.edges", "pipeline_versions.config"):
            assert f"jsonb_array_length({name}" in columns or name not in columns, statement


async def test_the_job_list_leaves_out_large_values(
    client: httpx.AsyncClient, app: FastAPI, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    graph = linear()
    accepted = await client.post(
        EXECUTE,
        json={
            "nodes": graph["nodes"],
            "edges": graph["edges"],
            "project_id": project,
            "config": {"query": QUERY},
        },
        headers=headers,
    )
    assert accepted.status_code == 202, accepted.text
    job_id = accepted.json()["job_id"]
    await worker.run_until_idle()
    async with app.state.sessionmaker() as session:
        await session.execute(
            update(Job)
            .where(Job.id == uuid.UUID(job_id))
            .values(
                payload=Job.payload.op("||")(
                    func.jsonb_build_object(
                        "note", "n" * 5000, "flag", True, "count", 3, "nothing", None
                    )
                )
            )
        )
        await session.commit()
        stored = await session.scalar(select(Job.payload).where(Job.id == uuid.UUID(job_id)))
    assert stored is not None and stored["graph"]

    listed = (await client.get(J, headers=headers)).json()
    item = next(j for j in listed["items"] if j["id"] == job_id)
    assert item["result"] is None
    assert item["payload"] == {
        "project_id": project,
        "query": QUERY,
        "flag": True,
        "count": 3,
        "nothing": None,
    }
    assert item["status"] == "completed"
    one = (await client.get(f"{J}/{job_id}", headers=headers)).json()
    assert one["result"] and one["payload"] == stored
