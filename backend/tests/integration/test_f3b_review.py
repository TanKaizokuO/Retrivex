# covers: F-PIP-02, F-PRJ-06, F-QRY-01, F-QRY-03, F-REC-01, F-CST-02
"""What the builder's assists are told by the server (review F3b: findings 3, 5 and 8, and the
`choices` and offline-reranker leftovers)."""

import uuid
from typing import Any

import httpx
from fastapi import FastAPI
from tests.evalkit import P
from tests.integration.test_index_safety import NEW, OLD, index
from tests.integration.test_pipeline_runs import (
    QUERY,
    Headers,
    L,
    app,
    create,
    env,
    linear,
    run,
    settings,
    worker,
)

from retrivex.db.models.document import Document
from retrivex.db.models.project import Project
from retrivex.jobs.worker import Worker

__all__ = ["app", "env", "settings", "worker"]  # fixtures

REPLACES = "replaces_project_chunks"
UNCHUNKED = "files_without_chunks"


async def index_warnings(
    client: httpx.AsyncClient, headers: Headers, project: str, graph: dict[str, Any]
) -> dict[str, str]:
    """`{code: message}` of the validation warnings about the project's chunks."""
    body = {"nodes": graph["nodes"], "edges": graph["edges"], "project_id": project}
    response = await client.post(f"{L}/validate", json=body, headers=headers)
    assert response.status_code == 200, response.text
    return {
        w["code"]: w["message"]
        for w in response.json()["warnings"]
        if w["code"] in (REPLACES, UNCHUNKED)
    }


async def document_ids(client: httpx.AsyncClient, headers: Headers, project: str) -> list[str]:
    response = await client.get(f"{P}/{project}/documents", headers=headers)
    return [d["id"] for d in response.json()["items"]]


async def add_ready_document(app: FastAPI, project: str) -> str:
    """A processed file that no chunk run has seen."""
    async with app.state.sessionmaker() as session:
        owner = (await session.get_one(Project, uuid.UUID(project))).owner_id
        document = Document(
            owner_id=owner,
            project_id=uuid.UUID(project),
            filename="new.txt",
            original_filename="new.txt",
            file_path=f"test/{uuid.uuid4()}",
            file_type="txt",
            status="ready",
            extracted_text="Gift cards cannot be refunded.",
        )
        session.add(document)
        await session.commit()
        return str(document.id)


# -- finding 3: the notice follows the stored chunks ----------------------------------------------


async def test_chunks_of_other_settings_than_the_project_says_are_reported(
    client: httpx.AsyncClient, app: FastAPI, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    same = linear(chunker={"chunk_size": 512, "overlap": 50}, embedder={"model": OLD})
    assert await index_warnings(client, headers, project, same) == {}  # nothing chunked yet

    await index(client, headers, worker, project)
    assert await index_warnings(client, headers, project, same) == {}

    # What a failed or cancelled chunker run leaves: its settings on the project, the old rows.
    async with app.state.sessionmaker() as session:
        row = await session.get_one(Project, uuid.UUID(project))
        chunking = {**row.corpus_config["chunking"], "chunk_size": 300}
        row.corpus_config = {**row.corpus_config, "chunking": chunking}
        await session.commit()
    other = linear(chunker={"chunk_size": 300, "overlap": 50}, embedder={"model": OLD})
    total = len(await document_ids(client, headers, project))
    found = await index_warnings(client, headers, project, other)
    assert list(found) == [REPLACES]
    assert found[REPLACES].startswith(f"{total} files would be chunked again")
    assert await index_warnings(client, headers, project, same) == {}


async def test_a_new_file_without_chunks_is_reported(
    client: httpx.AsyncClient, app: FastAPI, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    await index(client, headers, worker, project)
    added = await add_ready_document(app, project)
    graph = linear(chunker={"chunk_size": 512, "overlap": 50}, embedder={"model": OLD})
    found = await index_warnings(client, headers, project, graph)
    assert list(found) == [UNCHUNKED]
    assert found[UNCHUNKED].startswith("1 file has no chunks yet")

    listed = linear(
        source={"mode": "documents", "document_ids": [added]},
        chunker={"chunk_size": 300},
        embedder={"model": OLD},
    )
    assert list(await index_warnings(client, headers, project, listed)) == [UNCHUNKED]


async def test_after_a_run_on_chosen_documents_the_notice_follows_their_rows(
    client: httpx.AsyncClient, app: FastAPI, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    await index(client, headers, worker, project)
    listed = (await document_ids(client, headers, project))[0]
    chosen = linear(
        source={"mode": "documents", "document_ids": [listed]},
        chunker={"chunk_size": 300, "overlap": 50},
        embedder={"model": OLD},
    )
    assert list(await index_warnings(client, headers, project, chosen)) == [REPLACES]

    pipeline = await create(client, headers, chosen, project)
    assert (await run(client, headers, worker, pipeline))["status"] == "completed"
    # The listed file has these chunks now: nothing would be replaced.
    assert await index_warnings(client, headers, project, chosen) == {}
    # The project still says 512, but one file's rows are no longer of those settings.
    whole = linear(chunker={"chunk_size": 512, "overlap": 50}, embedder={"model": OLD})
    found = await index_warnings(client, headers, project, whole)
    assert found[REPLACES].startswith("1 file would be chunked again")


async def test_a_semantic_chunker_with_another_embedder_replaces_the_chunks(
    client: httpx.AsyncClient, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    await index(client, headers, worker, project, method="semantic")

    def graph(model: str) -> dict[str, Any]:
        chunker = {"primary": "semantic", "chunk_size": 512, "overlap": 50}
        return linear(chunker=chunker, embedder={"model": model})

    assert await index_warnings(client, headers, project, graph(OLD)) == {}
    assert list(await index_warnings(client, headers, project, graph(NEW))) == [REPLACES]


# -- finding 5: an empty choice of documents is not "all documents" --------------------------------


async def test_an_empty_document_list_in_a_filter_is_refused(
    client: httpx.AsyncClient, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    await index(client, headers, worker, project)
    empty = {"filters": {"document_ids": []}}
    for path, body in (
        ("query", {"query": QUERY, **empty}),
        ("pipeline-test", {"query": QUERY, "config": {"retrieval": empty}}),
    ):
        response = await client.post(f"{P}/{project}/{path}", json=body, headers=headers)
        assert response.status_code == 400, response.text
        assert response.json()["error"]["details"]["reason"] == "no_documents"
    for filters in (None, {}, {"document_ids": None}):
        response = await client.post(
            f"{P}/{project}/query", json={"query": QUERY, "filters": filters}, headers=headers
        )
        assert response.status_code == 200, response.text
        assert response.json()["results"]


# -- finding 8: the test retrieves as deep as a run and reranks as many --------------------------


async def test_a_pipeline_test_reranks_only_the_rerankers_candidates(
    client: httpx.AsyncClient, worker: Worker, env: tuple[Headers, str]
) -> None:
    headers, project = env
    await index(client, headers, worker, project, chunk_size=128, overlap=0)
    body = {
        "query": QUERY,
        "config": {
            "retrieval": {"method": "keyword", "top_k": 8},
            "rerank": {"method": "bm25", "top_k": 6, "candidates": 4},
            "judge": False,
        },
    }
    response = await client.post(f"{P}/{project}/pipeline-test", json=body, headers=headers)
    assert response.status_code == 200, response.text
    out = response.json()
    retrieved = [r["chunk_id"] for r in out["retrieval"]["results"]]
    assert len(retrieved) > 4
    reranked = {r["chunk_id"] for r in out["rerank"]["results"]}
    assert reranked == set(retrieved[:4])
    (stage,) = [s for s in out["trace"]["stages"] if s["name"] == "rerank"]
    assert stage["detail"]["candidates"] == 4


# -- leftovers: choices on POST /recommend, offline rerankers cost nothing ------------------------


async def test_a_recommendation_carries_its_choices(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    response = await client.post(
        "/api/v1/recommend", json={"priority": "accuracy", "doc_type": "legal"}, headers=headers
    )
    assert response.status_code == 200, response.text
    body = response.json()
    choices = body["choices"]
    primary = body["stages"]["chunking"]["primary"]["params"]
    assert choices["chunking"] == {k: primary[k] for k in ("method", "chunk_size", "overlap")}
    assert choices["embedding_model"] == body["stages"]["embedding"]["primary"]["id"]
    assert set(choices) == {"chunking", "retrieval", "reranking", "embedding_model"}


async def test_an_offline_reranker_is_not_charged(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()

    async def estimate(**body: Any) -> httpx.Response:
        return await client.post("/api/v1/cost/estimate-query", json=body, headers=headers)

    for reranker in ("bm25", "cross_encoder", "flashrank", "rrf"):
        response = await estimate(rerank=True, reranker=reranker)
        assert response.status_code == 200, response.text
        assert response.json()["breakdown"]["rerank"] == 0.0, reranker
    assert (await estimate(rerank=True, reranker="cohere")).json()["breakdown"]["rerank"] == 0.001
    assert (await estimate(reranker="llm_listwise")).json()["breakdown"]["rerank"] > 0
    assert (await estimate(rerank=True)).json()["breakdown"]["rerank"] == 0.001  # unnamed
    assert (await estimate(reranker="made-up")).status_code == 422
