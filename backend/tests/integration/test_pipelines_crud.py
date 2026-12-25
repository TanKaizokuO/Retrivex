# covers: F-PRJ-06
"""Stored pipelines: CRUD, versions, ownership and validation against a real project."""

import asyncio
import uuid
from typing import Any

import httpx
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from fastapi import FastAPI
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import create_async_engine
from tests.integration.conftest import BACKEND_DIR

from retrivex.db.base import Base
from retrivex.db.models import Document, ExecutionLog, Job, PipelineRun, PipelineVersion, Project
from retrivex.db.models.chunk import Chunk
from retrivex.pipeline.build import linear_graph
from retrivex.services.chunking_service import config_hash

API = "/api/v1/pipelines"
Headers = dict[str, str]


def graph(**configs: Any) -> dict[str, Any]:
    return linear_graph(reranker=False, **configs).model_dump(mode="json")


async def make(
    client: httpx.AsyncClient, headers: Headers, name: str = "p", **extra: Any
) -> dict[str, Any]:
    resp = await client.post(API, json={"name": name, **graph(), **extra}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def make_project(client: httpx.AsyncClient, headers: Headers) -> str:
    resp = await client.post("/api/v1/projects", json={"name": "corpus"}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def add_document(
    app: FastAPI, owner_id: str, project_id: str, body: str, status: str = "ready"
) -> str:
    async with app.state.sessionmaker() as session:
        document = Document(
            owner_id=uuid.UUID(owner_id),
            project_id=uuid.UUID(project_id),
            filename="d.txt",
            original_filename="d.txt",
            file_path=f"test/{uuid.uuid4()}",
            file_type="txt",
            status=status,
            extracted_text=body if status == "ready" else None,
        )
        session.add(document)
        await session.commit()
        return str(document.id)


async def validate(
    client: httpx.AsyncClient, headers: Headers, body: dict[str, Any]
) -> dict[str, Any]:
    resp = await client.post(f"{API}/validate", json=body, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def codes(report: dict[str, Any], kind: str = "errors") -> list[str]:
    return [issue["code"] for issue in report[kind]]


async def versions(client: httpx.AsyncClient, headers: Headers, pipeline_id: str) -> list[int]:
    resp = await client.get(f"{API}/{pipeline_id}/versions", headers=headers)
    assert resp.status_code == 200, resp.text
    return [v["version_number"] for v in resp.json()["items"]]


# -- access and rules ----------------------------------------------------------------------------


async def test_every_route_needs_sign_in(client: httpx.AsyncClient) -> None:
    one = f"{API}/{uuid.uuid4()}"
    for method, url in (
        ("GET", f"{API}/rules"),
        ("POST", f"{API}/validate"),
        ("POST", API),
        ("GET", API),
        ("GET", one),
        ("PATCH", one),
        ("DELETE", one),
        ("GET", f"{one}/versions"),
        ("GET", f"{one}/versions/1"),
    ):
        resp = await client.request(method, url)
        assert resp.status_code == 401, (method, url, resp.text)


async def test_rules_are_not_read_as_a_pipeline_id(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    body = (await client.get(f"{API}/rules", headers=await signup())).json()
    assert [n["type"] for n in body["node_types"]][:2] == ["source", "chunker"]
    assert {"source": "source", "target": "chunker"} in body["edges"]
    assert body["limits"] == {"max_nodes": 30, "max_edges": 60}


# -- create, read, update ------------------------------------------------------------------------


async def test_create_is_a_draft_at_version_one(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    created = await make(client, headers, "  First  ", description="d")
    assert created["name"] == "First"
    assert created["status"] == "draft"
    assert created["version"] == 1
    assert created["project_id"] is None and created["preset_id"] is None
    assert next(n["type"] for n in created["nodes"]) == "source"
    assert created["nodes"][1]["config"]["chunk_size"] == 512  # defaults are filled
    assert created["settings"]["queries_per_month"] == 1000

    fetched = (await client.get(f"{API}/{created['id']}", headers=headers)).json()
    assert fetched == created
    assert await versions(client, headers, created["id"]) == [1]


async def test_each_graph_change_is_a_version(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    created = await make(client, headers)
    url = f"{API}/{created['id']}"
    for number, size in ((2, 400), (3, 300)):
        new = graph(chunker={"chunk_size": size})
        body = {"nodes": new["nodes"], "edges": new["edges"]}
        resp = await client.patch(url, json=body, headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["version"] == number

    listed = (await client.get(f"{url}/versions", headers=headers)).json()
    assert [v["version_number"] for v in listed["items"]] == [3, 2, 1]
    assert listed["total"] == 3
    assert listed["items"][0]["node_count"] == 6
    first = (await client.get(f"{url}/versions/1", headers=headers)).json()
    assert first["config"]["nodes"] == created["nodes"]
    assert first["config"]["edges"] == created["edges"]
    assert first["config"]["settings"] == created["settings"]
    assert (await client.get(f"{url}/versions/4", headers=headers)).status_code == 404
    assert (await client.get(f"{url}/versions/{2**40}", headers=headers)).status_code == 422


async def test_settings_alone_are_a_version(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    created = await make(client, headers)
    resp = await client.patch(
        f"{API}/{created['id']}", json={"settings": {"queries_per_month": 5}}, headers=headers
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["version"] == 2
    assert resp.json()["nodes"] == created["nodes"]


async def test_rename_project_and_identical_graph_add_no_version(
    client: httpx.AsyncClient, signup
) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    created = await make(client, headers, description="keep")
    url = f"{API}/{created['id']}"

    renamed = (await client.patch(url, json={"name": "new"}, headers=headers)).json()
    assert renamed["name"] == "new"
    for key in ("nodes", "edges", "settings", "description", "version"):
        assert renamed[key] == created[key]

    project_id = await make_project(client, headers)
    moved = (await client.patch(url, json={"project_id": project_id}, headers=headers)).json()
    assert moved["project_id"] == project_id

    same = {k: created[k] for k in ("nodes", "edges", "settings")}
    again = (await client.patch(url, json=same, headers=headers)).json()
    assert again["version"] == 1
    assert again["updated_at"] == moved["updated_at"]  # nothing changed
    assert await versions(client, headers, created["id"]) == [1]

    cleared = (
        await client.patch(url, json={"description": None, "project_id": None}, headers=headers)
    ).json()
    assert cleared["description"] is None and cleared["project_id"] is None


async def test_a_change_of_value_type_is_saved(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    """`1 == True` in Python: the graphs are compared as JSON."""
    headers = await signup()
    one = graph(retriever={"filters": {"metadata": {"flag": 1}}})
    created = await make(client, headers, **one)
    other = graph(retriever={"filters": {"metadata": {"flag": True}}})
    resp = await client.patch(
        f"{API}/{created['id']}",
        json={"nodes": other["nodes"], "edges": other["edges"]},
        headers=headers,
    )
    assert resp.json()["version"] == 2


async def test_a_graph_change_returns_to_draft(
    client: httpx.AsyncClient, signup, app: FastAPI
) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    created = await make(client, headers)
    async with app.state.sessionmaker() as session:
        await session.execute(text("UPDATE pipelines SET status = 'completed'"))
        await session.commit()
    url = f"{API}/{created['id']}"
    assert (await client.patch(url, json={"name": "n"}, headers=headers)).json()[
        "status"
    ] == "completed"
    new = graph(chunker={"chunk_size": 300})
    changed = await client.patch(
        url, json={"nodes": new["nodes"], "edges": new["edges"]}, headers=headers
    )
    assert changed.json()["status"] == "draft"


async def test_incomplete_graph_saves_and_bad_input_does_not(
    client: httpx.AsyncClient, signup
) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    empty = await client.post(API, json={"name": "wip", "nodes": [], "edges": []}, headers=headers)
    assert empty.status_code == 201, empty.text

    node = {"id": "a", "type": "chunker"}
    bad: list[dict[str, Any]] = [
        {"name": "x", "nodes": [{"id": "a", "type": "loader"}], "edges": []},
        {"name": "x", "nodes": [{**node, "config": {"chunk_size": -1}}], "edges": []},
        {"name": "x", "nodes": [node, node], "edges": []},
        {"name": "x", "nodes": [node], "edges": [{"source": "a", "target": "gone"}]},
        {"name": "", "nodes": [], "edges": []},
        {"name": "   ", "nodes": [], "edges": []},
        {"name": "n" * 256, "nodes": [], "edges": []},
        {"name": "a\x00b", "nodes": [], "edges": []},
        {"name": "x", "description": "a\x00b", "nodes": [], "edges": []},
        {"name": "x", "nodes": [{**node, "label": "a\x00b"}], "edges": []},
        {"name": "x", "edges": []},
        {"name": "x", "nodes": [], "edges": [], "status": "completed"},
        {"name": "x", "nodes": [{"id": f"n{i}", "type": "source"} for i in range(31)], "edges": []},
    ]
    for body in bad:
        resp = await client.post(API, json=body, headers=headers)
        assert resp.status_code == 422, (body, resp.text)
        assert resp.json()["error"]["details"]["errors"][0]["loc"], body

    created = empty.json()
    url = f"{API}/{created['id']}"
    for patch in (
        {"name": None},
        {"nodes": None, "edges": None},
        {"settings": None},
        {"nodes": []},
        {"edges": []},
        {"status": "completed"},
        {"nodes": [node, node], "edges": []},
    ):
        resp = await client.patch(url, json=patch, headers=headers)
        assert resp.status_code == 422, (patch, resp.text)
    assert (await client.patch(url, json={}, headers=headers)).json() == created
    assert (await client.get(API, headers=headers)).json()["total"] == 1


async def test_list_is_paged_newest_first_and_filtered(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    project_id = await make_project(client, headers)
    first = await make(client, headers, "first", project_id=project_id)
    await make(client, headers, "second")
    listed = (await client.get(API, headers=headers)).json()
    assert [p["name"] for p in listed["items"]] == ["second", "first"]
    assert listed["total"] == 2 and listed["per_page"] == 20
    assert listed["items"][0]["node_count"] == 6
    assert "nodes" not in listed["items"][0]

    await client.patch(f"{API}/{first['id']}", json={"description": "d"}, headers=headers)
    listed = (await client.get(API, headers=headers)).json()
    assert [p["name"] for p in listed["items"]] == ["first", "second"]

    async def names(query: str) -> list[str]:
        resp = await client.get(f"{API}?{query}", headers=headers)
        assert resp.status_code == 200, resp.text
        return [p["name"] for p in resp.json()["items"]]

    assert await names(f"project_id={project_id}") == ["first"]
    assert await names("status=draft&per_page=1&page=2") == ["second"]
    assert await names("status=completed") == []
    assert (await client.get(f"{API}?per_page=100", headers=headers)).status_code == 200
    assert (await client.get(f"{API}?per_page=101", headers=headers)).status_code == 422
    assert (await client.get(f"{API}?status=nope", headers=headers)).status_code == 422


# -- ownership -----------------------------------------------------------------------------------


async def test_another_users_things_are_not_found(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    mine = await signup("a@example.com")
    theirs = await signup("b@example.com")
    pipeline = await make(client, mine)
    project_id = await make_project(client, mine)
    url = f"{API}/{pipeline['id']}"

    for method, target, body in (
        ("GET", url, None),
        ("PATCH", url, {"name": "stolen"}),
        ("DELETE", url, None),
        ("GET", f"{url}/versions", None),
        ("GET", f"{url}/versions/1", None),
        ("GET", f"{API}?project_id={project_id}", None),
        ("POST", API, {"name": "x", "nodes": [], "edges": [], "project_id": project_id}),
        ("POST", f"{API}/validate", {"nodes": [], "edges": [], "project_id": project_id}),
    ):
        resp = await client.request(method, target, json=body, headers=theirs)
        assert resp.status_code == 404, (method, target, resp.text)

    own = await make(client, theirs)
    resp = await client.patch(f"{API}/{own['id']}", json={"project_id": project_id}, headers=theirs)
    assert resp.status_code == 404
    assert (await client.get(API, headers=theirs)).json()["total"] == 1
    assert (await client.get(url, headers=mine)).json()["name"] == "p"


# -- delete --------------------------------------------------------------------------------------


async def count(app: FastAPI, model: type) -> int:
    async with app.state.sessionmaker() as session:
        return (await session.execute(select(func.count()).select_from(model))).scalar_one()


async def test_delete_removes_versions_runs_and_logs_and_cancels_the_job(
    client: httpx.AsyncClient, signup, app: FastAPI, user_id_of
) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    owner = uuid.UUID(await user_id_of(headers))
    pipeline = await make(client, headers)
    pipeline_id = uuid.UUID(pipeline["id"])
    async with app.state.sessionmaker() as session:
        version_id = (await session.execute(select(PipelineVersion.id))).scalar_one()
        job = Job(owner_id=owner, kind="pipeline.run", status="queued")
        session.add(job)
        await session.flush()
        run = PipelineRun(
            owner_id=owner,
            pipeline_id=pipeline_id,
            pipeline_version_id=version_id,
            job_id=job.id,
            input={"query": "q"},
        )
        session.add(run)
        await session.flush()
        session.add(
            ExecutionLog(
                pipeline_id=pipeline_id,
                pipeline_version_id=version_id,
                run_id=run.id,
                message="queued",
            )
        )
        await session.commit()
        job_id = job.id
        assert (run.status, run.mode, run.resumes, run.node_states) == ("pending", "full", 0, {})

    resp = await client.delete(f"{API}/{pipeline['id']}", headers=headers)
    assert resp.status_code == 200 and resp.json()["message"]
    assert (await client.get(f"{API}/{pipeline['id']}", headers=headers)).status_code == 404
    for model in (PipelineVersion, PipelineRun, ExecutionLog):
        assert await count(app, model) == 0, model
    async with app.state.sessionmaker() as session:
        assert (await session.get(Job, job_id)).status == "cancelled"


async def test_deleting_the_project_keeps_the_pipeline(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    project_id = await make_project(client, headers)
    pipeline = await make(client, headers, project_id=project_id)
    assert (await client.delete(f"/api/v1/projects/{project_id}", headers=headers)).is_success
    kept = (await client.get(f"{API}/{pipeline['id']}", headers=headers)).json()
    assert kept["project_id"] is None


# -- validate ------------------------------------------------------------------------------------


async def test_validate_without_a_project(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    body = graph()
    report = await validate(client, headers, body)
    assert report["valid"] and report["health"] == "yellow"
    assert codes(report, "warnings") == ["project_required"]
    assert report["estimated_cost"]["doc_char_count"] == 0

    report = await validate(client, headers, {**body, "for_run": True})
    assert codes(report) == ["project_required"] and report["health"] == "red"


async def test_validate_reads_the_graph_loosely(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    nodes = [{"id": "n1", "type": "loader"}, 7, {"id": "n2", "type": "chunker", "label": "a\x00"}]
    report = await validate(client, headers, {"nodes": nodes, "edges": ["x"]})
    assert {"unknown_node_type", "invalid_node", "invalid_edge"} <= set(codes(report))
    big = {"nodes": [{}] * 31, "edges": []}
    assert "too_large" in codes(await validate(client, headers, big))
    for body in (
        {"nodes": [{}] * 201, "edges": []},
        {"nodes": [], "edges": [{}] * 401},
        {"nodes": []},
    ):
        resp = await client.post(f"{API}/validate", json=body, headers=headers)
        assert resp.status_code == 422, resp.text


async def test_validate_checks_the_projects_documents(
    client: httpx.AsyncClient, signup, app: FastAPI, user_id_of
) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    owner = await user_id_of(headers)
    project_id = await make_project(client, headers)
    body = {**graph(), "project_id": project_id}

    report = await validate(client, headers, body)
    assert codes(report, "warnings") == ["no_ready_documents"]
    report = await validate(client, headers, {**body, "for_run": True})
    assert codes(report) == ["no_ready_documents"]

    ready = await add_document(app, owner, project_id, "word " * 100)
    await add_document(app, owner, project_id, "x" * 40)
    pending = await add_document(app, owner, project_id, "", status="pending")
    report = await validate(client, headers, {**body, "for_run": True})
    assert report["valid"] and report["health"] == "green", report
    assert report["estimated_cost"]["doc_char_count"] == 540

    other = await signup("b@example.com")
    other_project = await make_project(client, other)
    foreign = await add_document(app, await user_id_of(other), other_project, "secret")
    elsewhere = await add_document(app, owner, await make_project(client, headers), "mine")

    def listed(*ids: str) -> dict[str, Any]:
        chosen = graph(source={"mode": "documents", "document_ids": list(ids)})
        return {**chosen, "project_id": project_id}

    report = await validate(client, headers, listed(ready))
    assert report["health"] == "green", report
    assert report["estimated_cost"]["doc_char_count"] == 500

    unknown = str(uuid.uuid4())
    report = await validate(client, headers, listed(ready, foreign, unknown, elsewhere))
    assert [(e["code"], e["field"], e["node_id"]) for e in report["errors"]] == [
        ("document_not_in_project", f"document_ids.{i}", "source-1") for i in (1, 2, 3)
    ]
    assert len({e["message"] for e in report["errors"]}) == 1  # foreign looks like unknown
    assert foreign not in str(report["errors"])
    assert report["estimated_cost"]["doc_char_count"] == 500

    report = await validate(client, headers, listed(ready, pending))
    assert report["valid"]
    assert [(w["code"], w["field"]) for w in report["warnings"]] == [
        ("no_ready_documents", "document_ids.1")
    ]
    report = await validate(client, headers, {**listed(ready, pending), "for_run": True})
    assert codes(report) == ["no_ready_documents"]


async def test_validate_warns_when_the_projects_chunks_would_be_replaced(
    client: httpx.AsyncClient, signup, app: FastAPI, user_id_of
) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    project_id = await make_project(client, headers)
    text_ = "word " * 100
    document_id = await add_document(app, await user_id_of(headers), project_id, text_)
    config = linear_graph().nodes[1].config.to_chunk_config()  # type: ignore[union-attr]
    async with app.state.sessionmaker() as session:
        session.add(
            Chunk(
                document_id=uuid.UUID(document_id),
                project_id=uuid.UUID(project_id),
                chunk_index=0,
                text=text_,
                start_char=0,
                end_char=len(text_),
                chunking_method=config.method,
                chunk_size=config.chunk_size,
                chunk_overlap=config.overlap,
                config_hash=config_hash(config, text_),
                chunk_metadata={},
                token_count=100,
            )
        )
        await session.commit()

    body = {**graph(), "project_id": project_id}
    assert (await validate(client, headers, body))["health"] == "green"

    other = {**graph(chunker={"chunk_size": 300}), "project_id": project_id}
    report = await validate(client, headers, other)
    assert [(w["code"], w["node_id"]) for w in report["warnings"]] == [
        ("replaces_project_chunks", "chunker-1")
    ]
    # the stored rows are compared: what the project's settings say does not matter
    async with app.state.sessionmaker() as session:
        project = await session.get_one(Project, uuid.UUID(project_id))
        project.corpus_config = {"chunking": {"method": "recursive", "chunk_size": -5}}
        await session.commit()
    assert (await validate(client, headers, body))["health"] == "green"

    # a chunker whose config could not be read is not compared: the error says enough
    broken = graph()
    broken["nodes"][1]["config"] = {"chunk_size": "x"}
    report = await validate(client, headers, {**broken, "project_id": project_id})
    assert codes(report) == ["invalid_config"] and report["warnings"] == []


# -- concurrency and migration -------------------------------------------------------------------


async def test_an_expected_version_that_is_not_the_stored_one_saves_nothing(
    client: httpx.AsyncClient, signup
) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    pipeline = await make(client, headers)
    url = f"{API}/{pipeline['id']}"
    elsewhere = await client.patch(url, json=graph(chunker={"chunk_size": 999}), headers=headers)
    assert elsewhere.json()["version"] == 2

    for body in (graph(chunker={"chunk_size": 300}), {"name": "mine"}):
        response = await client.patch(url, json={**body, "expected_version": 1}, headers=headers)
        assert response.status_code == 409, response.text
        details = response.json()["error"]["details"]
        assert details["reason"] == "version_changed"
        assert details["current_version"] == 2

    stored = (await client.get(url, headers=headers)).json()
    assert (stored["version"], stored["name"]) == (2, "p")
    assert stored["nodes"] == elsewhere.json()["nodes"]
    assert await versions(client, headers, pipeline["id"]) == [2, 1]


async def test_saves_in_a_row_and_a_project_change_raise_no_false_conflict(
    client: httpx.AsyncClient, signup
) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    pipeline = await make(client, headers)
    url = f"{API}/{pipeline['id']}"
    version = pipeline["version"]
    changes: list[dict[str, Any]] = [
        {"project_id": await make_project(client, headers)},
        {"name": "renamed"},
        graph(chunker={"chunk_size": 300}),
        graph(chunker={"chunk_size": 300}),  # nothing changed: the same version again
        {"settings": {"queries_per_month": 5}},
        {"description": "d"},
    ]
    seen = []
    for body in changes:
        response = await client.patch(
            url, json={**body, "expected_version": version}, headers=headers
        )
        assert response.status_code == 200, response.text
        version = response.json()["version"]
        seen.append(version)
    assert seen == [1, 1, 2, 2, 3, 3]
    # Without it, as before: the last write wins.
    response = await client.patch(url, json={"name": "again"}, headers=headers)
    assert response.status_code == 200, response.text


async def test_concurrent_patches_get_distinct_versions(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    created = await make(client, headers)

    async def patch(size: int) -> int:
        new = graph(chunker={"chunk_size": size})
        resp = await client.patch(
            f"{API}/{created['id']}",
            json={"nodes": new["nodes"], "edges": new["edges"]},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        return resp.json()["version"]

    numbers = await asyncio.gather(*(patch(200 + 10 * i) for i in range(6)))
    assert sorted(numbers) == [2, 3, 4, 5, 6, 7]
    assert await versions(client, headers, created["id"]) == [7, 6, 5, 4, 3, 2, 1]


def test_migration_0008_downgrades_and_upgrades(database_url: str) -> None:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "src/retrivex/db/migrations"))
    config.attributes["sqlalchemy_url"] = database_url

    async def tables() -> set[str]:
        engine = create_async_engine(database_url)
        try:
            async with engine.connect() as conn:
                rows = await conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                )
                return {row[0] for row in rows}
        finally:
            await engine.dispose()

    ours = {"pipelines", "pipeline_versions", "pipeline_runs", "execution_logs"}
    try:
        command.downgrade(config, "0007")
        left = asyncio.run(tables())
        assert not ours & left and "evaluations" in left
    finally:
        command.upgrade(config, "head")  # put the schema back for the tests that follow
    assert ours <= asyncio.run(tables())
    # The models and the migrations describe the same schema (the HNSW indexes are SQL only).
    drift = [
        diff
        for diff in asyncio.run(schema_drift(database_url))
        if not (diff[0] == "remove_index" and diff[1].name.startswith("ix_chunk_embeddings_hnsw"))
    ]
    assert drift == []


async def schema_drift(database_url: str) -> list[Any]:
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            return await conn.run_sync(
                lambda sync: compare_metadata(MigrationContext.configure(sync), Base.metadata)
            )
    finally:
        await engine.dispose()
