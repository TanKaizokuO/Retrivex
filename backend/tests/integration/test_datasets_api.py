"""Datasets CRUD and JSONL import, the synthesize job and project sample queries.

covers: X-BEN-01, X-BEN-02, F-PRJ-03
"""

import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import update

from retrivex.config import Settings
from retrivex.db.models.project import Project
from retrivex.ingest.processing import JOB_KIND as PROCESS_KIND
from retrivex.ingest.processing import process_document
from retrivex.jobs.worker import Worker
from retrivex.main import create_app
from retrivex.services import dataset_service

P = "/api/v1/projects"
D = "/api/v1/datasets"
ROOT = Path(__file__).resolve().parents[3]
CORPUS = ROOT / "samples" / "corpus"
GOLDEN = ROOT / "samples" / "golden" / "acme.jsonl"

ITEM = {
    "id": "q1",
    "group": "technical",
    "question": "Which port does the server use?",
    "answer": "7420",
    "evidence": ["The server listens on port 7420 by default"],
    "doc": "acme_vector_store_guide.md",
}


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return Settings(
        database_url=database_url,
        environment="test",
        upload_dir=str(tmp_path / "uploads"),
        job_backoff_base_seconds=0,
        llm_provider="fake",
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def worker(app: FastAPI, settings: Settings) -> Worker:
    return Worker(
        app.state.sessionmaker,
        settings,
        handlers={
            PROCESS_KIND: process_document,
            dataset_service.JOB_KIND: dataset_service.synthesize_dataset,
        },
    )


async def make_project(
    client: httpx.AsyncClient, headers: dict[str, str], worker: Worker, files: list[Path]
) -> str:
    pid = (await client.post(P, json={"name": "p"}, headers=headers)).json()["id"]
    for path in files:
        resp = await client.post(
            f"{P}/{pid}/documents",
            files={"file": (path.name, path.read_bytes())},
            headers=headers,
        )
        assert resp.status_code == 201, resp.text
    assert await worker.run_until_idle() == len(files)
    return str(pid)


@pytest.fixture
async def corpus(
    client: httpx.AsyncClient,
    signup,
    worker: Worker,  # type: ignore[no-untyped-def]
) -> AsyncIterator[tuple[str, dict[str, str]]]:
    """A project holding the whole sample corpus, processed: (project id, headers)."""
    headers = await signup()
    files = sorted(p for p in CORPUS.iterdir() if p.name != "manifest.json")
    yield await make_project(client, headers, worker, files), headers


async def run_job(
    client: httpx.AsyncClient, worker: Worker, headers: dict[str, str], resp: httpx.Response
) -> dict[str, Any]:
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["job_id"]
    await worker.run_until_idle()
    job: dict[str, Any] = (await client.get(f"/api/v1/jobs/{job_id}", headers=headers)).json()
    return job


# -- CRUD ----------------------------------------------------


async def test_dataset_crud_and_pagination(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    created = await client.post(
        D, json={"name": "first", "description": "d", "items": [ITEM]}, headers=h
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert (body["name"], body["source"], body["item_count"]) == ("first", "manual", 1)
    assert body["items"][0]["spans"] == [] and body["unresolved"] == []
    did = body["id"]
    for name in ("second", "third"):
        assert (await client.post(D, json={"name": name}, headers=h)).status_code == 201

    page = (await client.get(D, params={"per_page": 2}, headers=h)).json()
    assert (page["total"], page["page"], page["per_page"], len(page["items"])) == (3, 1, 2, 2)
    assert "items" not in page["items"][0] and page["items"][0]["item_count"] in (0, 1)

    got = (await client.get(f"{D}/{did}", headers=h)).json()
    assert got["items"][0]["id"] == "q1"

    patched = await client.patch(
        f"{D}/{did}", json={"name": "renamed", "items": [ITEM, {**ITEM, "id": "q2"}]}, headers=h
    )
    assert patched.status_code == 200
    assert (patched.json()["name"], patched.json()["item_count"]) == ("renamed", 2)
    assert (await client.patch(f"{D}/{did}", json={"name": None}, headers=h)).status_code == 400
    dup = await client.patch(f"{D}/{did}", json={"items": [ITEM, ITEM]}, headers=h)
    assert dup.status_code == 400

    assert (await client.delete(f"{D}/{did}", headers=h)).status_code == 200
    assert (await client.get(f"{D}/{did}", headers=h)).status_code == 404
    assert (await client.get(D, headers=h)).json()["total"] == 2


async def test_validation_errors(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    assert (await client.post(D, json={"name": ""}, headers=h)).status_code == 422
    assert (await client.post(D, json={"name": "x", "extra": 1}, headers=h)).status_code == 422
    short = {**ITEM, "evidence": ["too short"]}
    assert (
        await client.post(D, json={"name": "x", "items": [short]}, headers=h)
    ).status_code == 422
    assert (await client.get(D, params={"per_page": 101}, headers=h)).status_code == 422


async def test_datasets_are_private_and_need_sign_in(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
) -> None:
    a = await signup("a@example.com")
    b = await signup("b@example.com")
    did = (await client.post(D, json={"name": "mine"}, headers=a)).json()["id"]
    assert (await client.get(f"{D}/{did}", headers=b)).status_code == 404
    assert (await client.patch(f"{D}/{did}", json={"name": "x"}, headers=b)).status_code == 404
    assert (await client.delete(f"{D}/{did}", headers=b)).status_code == 404
    assert (await client.get(D, headers=b)).json()["total"] == 0
    pid = (await client.post(P, json={"name": "p"}, headers=a)).json()["id"]
    foreign = await client.post(D, json={"name": "x", "project_id": pid}, headers=b)
    assert foreign.status_code == 404
    assert (await client.get(D)).status_code == 401
    assert (await client.get(f"{P}/{pid}/sample-queries", headers=b)).status_code == 404
    unknown = await client.post(f"{P}/{pid}/datasets/synthesize", json={}, headers=b)
    assert unknown.status_code == 404
    assert (await client.get(f"{D}/{uuid.uuid4()}", headers=a)).status_code == 404


async def test_deleting_the_project_deletes_its_datasets(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
) -> None:
    h = await signup()
    pid = (await client.post(P, json={"name": "p"}, headers=h)).json()["id"]
    did = (await client.post(D, json={"name": "d", "project_id": pid}, headers=h)).json()["id"]
    assert (await client.delete(f"{P}/{pid}", headers=h)).status_code == 200
    assert (await client.get(f"{D}/{did}", headers=h)).status_code == 404


# -- import ----------------------------------------------------


async def test_import_golden_resolves_every_quote_against_the_project(
    client: httpx.AsyncClient,
    corpus,  # type: ignore[no-untyped-def]
) -> None:
    pid, h = corpus
    resp = await client.post(
        f"{D}/import",
        data={"name": "golden", "project_id": pid},
        files={"file": ("acme.jsonl", GOLDEN.read_bytes())},
        headers=h,
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["source"] == "imported" and body["item_count"] >= 60
    assert body["unresolved"] == []  # the extracted text stored by the API matches bench.golden
    answerable = [i for i in body["items"] if i["evidence"]]
    assert all(len(i["spans"]) == len(i["evidence"]) for i in answerable)
    assert sum(1 for i in body["items"] if not i["evidence"]) >= 5
    stored = (await client.get(f"{D}/{body['id']}", headers=h)).json()
    assert stored["items"][0]["spans"] == body["items"][0]["spans"]
    listed = (await client.get(D, params={"project_id": pid}, headers=h)).json()
    assert listed["total"] == 1


async def test_import_reports_quotes_missing_from_the_project(
    client: httpx.AsyncClient,
    corpus,  # type: ignore[no-untyped-def]
) -> None:
    pid, h = corpus
    bad = {**ITEM, "evidence": ["This quote is nowhere in the document text."]}
    line = json.dumps(bad)
    resp = await client.post(
        f"{D}/import",
        data={"name": "x", "project_id": pid},
        files={"file": ("x.jsonl", line.encode())},
        headers=h,
    )
    assert resp.status_code == 201
    assert resp.json()["unresolved"] == [{"item_id": "q1", "quote_index": 0}]


async def test_import_rejects_bad_files(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    h = await signup()

    async def post(content: bytes) -> httpx.Response:
        return await client.post(
            f"{D}/import", data={"name": "x"}, files={"file": ("x.jsonl", content)}, headers=h
        )

    ok = await post(json.dumps(ITEM).encode())
    assert ok.status_code == 201 and ok.json()["unresolved"] == []  # no project: nothing to resolve
    bad = await post(json.dumps(ITEM).encode() + b"\nnot json\n")
    assert bad.status_code == 400 and "line 2" in bad.json()["error"]["message"]
    invalid = await post(b'{"id": "x"}')
    assert invalid.status_code == 400 and "invalid item" in invalid.json()["error"]["message"]
    assert (await post(b"\n\n")).status_code == 400
    assert (await post(b"\xff\xfe\x00")).status_code == 400
    missing = await client.post(f"{D}/import", files={"file": ("x", b"{}")}, headers=h)
    assert missing.status_code == 422


# -- synthesize ----------------------------------------------------


async def test_a_synthesis_that_finds_the_limit_reached_stores_nothing(
    client: httpx.AsyncClient,
    corpus,
    app: FastAPI,
    settings: Settings,  # type: ignore[no-untyped-def]
) -> None:
    pid, h = corpus
    created = await client.post(D, json={"name": "mine", "items": [ITEM]}, headers=h)
    assert created.status_code == 201
    # The limit fills up between the request and the job: here the job's limit is simply lower.
    strict = Worker(
        app.state.sessionmaker,
        settings.model_copy(update={"max_datasets_per_user": 1}),
        handlers={dataset_service.JOB_KIND: dataset_service.synthesize_dataset},
    )
    resp = await client.post(f"{P}/{pid}/datasets/synthesize", json={"n": 4}, headers=h)
    job = await run_job(client, strict, h, resp)
    assert job["status"] == "failed", job
    assert "limit of 1 datasets" in job["error"]
    assert (await client.get(D, headers=h)).json()["total"] == 1


async def test_synthesize_offline_is_deterministic_and_stored(
    client: httpx.AsyncClient,
    corpus,
    worker: Worker,  # type: ignore[no-untyped-def]
) -> None:
    pid, h = corpus
    first = await run_job(
        client,
        worker,
        h,
        await client.post(
            f"{P}/{pid}/datasets/synthesize", json={"n": 12, "name": "syn"}, headers=h
        ),
    )
    assert first["status"] == "completed", first
    result = first["result"]
    assert (result["mode"], result["provider"], result["count"], result["status"]) == (
        "offline",
        "offline",
        12,
        "ok",
    )
    dataset = (await client.get(f"{D}/{result['dataset_id']}", headers=h)).json()
    assert (dataset["source"], dataset["name"], dataset["project_id"]) == ("synthetic", "syn", pid)
    assert len(dataset["items"]) == 12
    assert all(i["source"] == "synthetic" and i["spans"] for i in dataset["items"])

    second = await run_job(
        client,
        worker,
        h,
        await client.post(f"{P}/{pid}/datasets/synthesize", json={"n": 12}, headers=h),
    )
    again = (await client.get(f"{D}/{second['result']['dataset_id']}", headers=h)).json()
    assert [i["id"] for i in again["items"]] == [i["id"] for i in dataset["items"]]
    assert again["name"] == "Synthetic questions"


async def test_synthesize_with_the_fake_llm_is_labelled(
    client: httpx.AsyncClient,
    corpus,
    worker: Worker,  # type: ignore[no-untyped-def]
) -> None:
    pid, h = corpus
    job = await run_job(
        client,
        worker,
        h,
        await client.post(
            f"{P}/{pid}/datasets/synthesize", json={"n": 6, "mode": "llm"}, headers=h
        ),
    )
    assert job["status"] == "completed", job
    result = job["result"]
    assert (result["mode"], result["provider"], result["count"]) == ("llm", "fake", 6)
    assert result["llm_calls"] >= 3 and result["rejected"] == 0 and result["errors"] == []
    assert job["progress"] == 100


async def test_synthesize_rejects_bad_requests(
    client: httpx.AsyncClient,
    corpus,
    signup,
    worker: Worker,  # type: ignore[no-untyped-def]
) -> None:
    pid, h = corpus
    url = f"{P}/{pid}/datasets/synthesize"
    assert (await client.post(url, json={"n": 0}, headers=h)).status_code == 422
    assert (await client.post(url, json={"n": 201}, headers=h)).status_code == 422
    assert (await client.post(url, json={"mode": "magic"}, headers=h)).status_code == 422
    empty = (await client.post(P, json={"name": "empty"}, headers=h)).json()["id"]
    resp = await client.post(f"{P}/{empty}/datasets/synthesize", json={}, headers=h)
    assert resp.status_code == 400
    first = await client.post(url, json={"n": 3}, headers=h)
    assert first.status_code == 202
    again = await client.post(url, json={"n": 3}, headers=h)
    assert again.status_code == 409
    await worker.run_until_idle()
    assert (await client.post(url, json={"n": 3}, headers=h)).status_code == 202


# -- sample queries ----------------------------------------------------


async def test_sample_queries_for_an_empty_project_is_empty(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
) -> None:
    h = await signup()
    pid = (await client.post(P, json={"name": "p"}, headers=h)).json()["id"]
    resp = await client.get(f"{P}/{pid}/sample-queries", headers=h)
    assert resp.status_code == 200 and resp.json() == {"queries": []}


async def test_sample_queries_from_documents_then_doc_type(
    client: httpx.AsyncClient,
    corpus,  # type: ignore[no-untyped-def]
) -> None:
    pid, h = corpus
    resp = await client.get(f"{P}/{pid}/sample-queries", headers=h)
    assert resp.status_code == 200
    queries = resp.json()["queries"]
    assert 1 <= len(queries) <= 8
    assert len({q["query"].casefold() for q in queries}) == len(queries)
    assert {q["source"] for q in queries} <= {"ai_profile", "content_sample", "doc_type"}
    samples = [q for q in queries if q["source"] == "content_sample"]
    assert len(samples) == 8 or len(samples) < len(queries)
    assert all(len(q["query"]) <= 150 and len(q["query"]) > 15 for q in samples)


async def test_sample_queries_prefer_the_ai_profile(
    client: httpx.AsyncClient,
    corpus,
    app: FastAPI,  # type: ignore[no-untyped-def]
) -> None:
    pid, h = corpus
    profile = {"sample_queries": ["What is the retention period?", "Who owns the policy?"]}
    async with app.state.sessionmaker() as session:
        await session.execute(
            update(Project).where(Project.id == uuid.UUID(pid)).values(content_profile=profile)
        )
        await session.commit()
    queries = (await client.get(f"{P}/{pid}/sample-queries", headers=h)).json()["queries"]
    assert [q["source"] for q in queries[:2]] == ["ai_profile", "ai_profile"]
    assert queries[0]["query"] == "What is the retention period?"
    assert len(queries) <= 8
    assert all(q["source"] != "ai_profile" for q in queries[2:])


async def test_sample_queries_fill_with_doc_type_for_a_tiny_project(
    client: httpx.AsyncClient,
    signup,
    worker: Worker,
    app: FastAPI,  # type: ignore[no-untyped-def]
) -> None:
    h = await signup()
    pid = await make_project(client, h, worker, [CORPUS / "faq.txt"])
    async with app.state.sessionmaker() as session:
        await session.execute(
            update(Project).where(Project.id == uuid.UUID(pid)).values(dominant_doc_type="txt")
        )
        await session.commit()
    queries = (await client.get(f"{P}/{pid}/sample-queries", headers=h)).json()["queries"]
    sources = [q["source"] for q in queries]
    assert sources[0] == "content_sample" and "doc_type" in sources
    assert sources == sorted(sources, key=["ai_profile", "content_sample", "doc_type"].index)


# -- review F4 ---------------------------------------------------------------------------------


async def _import(
    client: httpx.AsyncClient, headers: dict[str, str], rows: list[dict[str, Any]], **data: str
) -> httpx.Response:
    content = "".join(json.dumps(row) + "\n" for row in rows).encode()
    return await client.post(
        f"{D}/import",
        data={"name": "d", **data},
        files={"file": ("d.jsonl", content)},
        headers=headers,
    )


async def test_import_refuses_more_items_than_an_edit_may_send(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
) -> None:
    h = await signup()
    rows = [{"id": str(i), "group": "g", "question": "q"} for i in range(2001)]
    refused = await _import(client, h, rows)
    assert refused.status_code == 400, refused.text
    message = refused.json()["error"]["message"]
    assert "2000" in message and "2001" in message
    assert (await client.get(D, headers=h)).json()["total"] == 0

    accepted = await _import(client, h, rows[:2000])
    assert accepted.status_code == 201, accepted.text
    items = accepted.json()["items"]
    smaller = await client.patch(
        f"{D}/{accepted.json()['id']}", json={"items": items[1:]}, headers=h
    )
    assert smaller.status_code == 200, smaller.text


async def test_import_refuses_a_dataset_no_edit_could_send_back(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
) -> None:
    """Under 10 MB as a file, over the 8 MB a JSON request may be."""
    h = await signup()
    rows = [{"id": str(i), "group": "g", "question": "q" * 8_600} for i in range(1000)]
    refused = await _import(client, h, rows)
    assert refused.status_code == 400, refused.text
    assert "8 MB" in refused.json()["error"]["message"]
    assert (await client.get(D, headers=h)).json()["total"] == 0


async def test_a_nul_character_is_refused_on_import_create_and_update(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
) -> None:
    h = await signup()
    bad = {**ITEM, "question": "a\x00b"}

    imported = await _import(client, h, [ITEM, {**bad, "id": "q2"}])
    assert imported.status_code == 400, imported.text
    assert "line 2" in imported.json()["error"]["message"]
    assert "question" in imported.json()["error"]["message"]
    for field in ("name", "description"):
        resp = await _import(client, h, [ITEM], **{field: "a\x00b"})
        assert resp.status_code == 400, resp.text
        assert field in resp.json()["error"]["message"]

    for body in ({"name": "a\x00"}, {"name": "a", "description": "\x00"}):
        assert (await client.post(D, json=body, headers=h)).status_code == 422
    assert (await client.post(D, json={"name": "a", "items": [bad]}, headers=h)).status_code == 422
    did = (await client.post(D, json={"name": "a"}, headers=h)).json()["id"]
    for body in ({"name": "a\x00"}, {"description": "\x00"}, {"items": [bad]}):
        assert (await client.patch(f"{D}/{did}", json=body, headers=h)).status_code == 422


async def test_the_list_can_give_a_projects_datasets_with_the_unassigned_ones(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
) -> None:
    a = await signup("a@example.com")
    b = await signup("b@example.com")
    mine = (await client.post(P, json={"name": "mine"}, headers=a)).json()["id"]
    other = (await client.post(P, json={"name": "other"}, headers=a)).json()["id"]
    # The project's dataset is the oldest, so every other one is more recently updated.
    for name, project in (("of mine", mine), ("of other", other), ("unassigned", None)):
        body = {"name": name, "project_id": project}
        assert (await client.post(D, json=body, headers=a)).status_code == 201

    params = {"project_id": mine, "include_unassigned": "true", "per_page": "1"}
    first = (await client.get(D, params=params, headers=a)).json()
    assert first["total"] == 2 and [d["name"] for d in first["items"]] == ["of mine"]
    both = (await client.get(D, params={**params, "per_page": "100"}, headers=a)).json()
    assert [d["name"] for d in both["items"]] == ["of mine", "unassigned"]
    only = (await client.get(D, params={"project_id": mine}, headers=a)).json()
    assert [d["name"] for d in only["items"]] == ["of mine"]
    # Another user's project is not found.
    assert (await client.get(D, params=params, headers=b)).status_code == 404
