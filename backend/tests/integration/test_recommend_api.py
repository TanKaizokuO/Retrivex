"""Recommendation, suggestion and vocabulary endpoints.

covers: F-REC-01, F-REC-07, F-REC-08, F-SUG-03, F-SUG-06
"""

import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

import evalkit
from retrivex.config import Settings
from retrivex.db.models.project import Project
from retrivex.jobs.worker import Worker
from retrivex.main import create_app

V = "/api/v1"
P = f"{V}/projects"
TEXT = (
    "# Returns policy\n\n"
    + "Customers may return items within thirty days. A receipt is needed for a refund.\n\n" * 8
    + "## Exchanges\n\nExchanges are handled at the counter. Opened items are checked first.\n"
)
SHARED = ("stages", "confidence", "summary", "why_not", "alternatives", "estimates", "warnings")


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return evalkit.make_settings(database_url, tmp_path / "uploads")


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def worker(app: FastAPI, settings: Settings) -> Worker:
    return evalkit.make_worker(app, settings)


@pytest.fixture
async def headers(signup) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return await signup()


async def text_project(client: httpx.AsyncClient, headers: dict[str, str], worker: Worker) -> str:
    pid = (await client.post(P, json={"name": "rec"}, headers=headers)).json()["id"]
    resp = await client.post(
        f"{P}/{pid}/documents", files={"file": ("policy.txt", TEXT.encode())}, headers=headers
    )
    assert resp.status_code == 201, resp.text
    await worker.run_until_idle()
    return str(pid)


async def ok(
    client: httpx.AsyncClient, headers: dict[str, str], path: str, body: dict[str, Any] | None
) -> dict[str, Any]:
    resp = await client.post(f"{V}{path}", json=body, headers=headers)
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


async def test_all_routes_need_a_user(client: httpx.AsyncClient) -> None:
    for path in ("/recommend", "/suggest/recommend", f"/projects/{uuid.uuid4()}/recommend"):
        assert (await client.post(f"{V}{path}", json={})).status_code == 401
    assert (await client.get(f"{V}/vocabulary")).status_code == 401


async def test_vocabulary_lists_every_stage(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    resp = await client.get(f"{V}/vocabulary", headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body["stages"]) == {"chunking", "retrieval", "reranking", "embedding"}
    assert len(body["node_types"]) == 7
    hybrid = next(t for t in body["stages"]["retrieval"] if t["id"] == "hybrid")
    assert hybrid["available"] is True
    assert body["defaults"]["embedding_model"] == "retrivex-hash-384"


async def test_recommend_from_requirements(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    body = await ok(client, headers, "/recommend", {"priority": "speed", "doc_type": "Legal"})
    assert body["mode"] == "requirements"
    assert body["inputs"]["doc_type"] == "legal"
    assert body["stages"]["chunking"]["primary"]["id"] == "recursive"
    assert body["stages"]["retrieval"]["primary"]["id"] == "semantic"
    for bad in ({"priority": "fastest"}, {"surprise": 1}, {"profile": {}}):
        resp = await client.post(f"{V}/recommend", json=bad, headers=headers)
        assert resp.status_code == 422, bad


async def test_the_same_profile_gets_the_same_recommendation_everywhere(
    client: httpx.AsyncClient, headers: dict[str, str], worker: Worker
) -> None:
    pid = await text_project(client, headers, worker)
    analysis = await ok(client, headers, f"/projects/{pid}/analyze", None)
    project = await ok(client, headers, f"/projects/{pid}/recommend", None)
    profile = await ok(client, headers, "/suggest/profile", {"text": TEXT})
    # A project of one document is a small corpus.
    direct = await ok(client, headers, "/recommend", {"profile": profile, "corpus_size": "small"})
    by_profile = await ok(
        client, headers, "/suggest/recommend", {"profile": profile, "corpus_size": "small"}
    )
    by_text = await ok(
        client, headers, "/suggest/recommend", {"text": TEXT, "corpus_size": "small"}
    )

    for other in (project, by_profile["recommendation"], by_text["recommendation"]):
        for key in SHARED:
            assert other[key] == direct[key], key
    for key in SHARED:
        assert analysis["pipeline_recommendation"][key] == direct[key], key
    chunking = direct["stages"]["chunking"]["primary"]
    assert by_text["primary"]["chunking_method"] == chunking["id"]
    assert by_text["primary"]["chunk_size"] == chunking["params"]["chunk_size"]
    assert len(by_text["alternatives"]) == 2


async def test_project_recommendation_is_persisted(
    client: httpx.AsyncClient, headers: dict[str, str], worker: Worker
) -> None:
    pid = await text_project(client, headers, worker)
    early = await client.post(f"{P}/{pid}/recommend", headers=headers)
    assert early.status_code == 400
    assert early.json()["error"]["details"]["reason"] == "not_analyzed"

    analyzed = await client.post(
        f"{P}/{pid}/analyze", params={"priority": "cost", "budget": "low"}, headers=headers
    )
    assert analyzed.status_code == 200, analyzed.text
    inherited = await ok(client, headers, f"/projects/{pid}/recommend", None)
    assert (inherited["priority"], inherited["budget"]) == ("cost", "low")
    changed = await ok(client, headers, f"/projects/{pid}/recommend", {"priority": "speed"})
    assert (changed["priority"], changed["budget"]) == ("speed", "low")

    detail = (await client.get(f"{P}/{pid}", headers=headers)).json()
    stored = detail["analysis_result"]
    assert stored["recommendation"] == changed
    assert stored["content_signals"] == analyzed.json()["content_signals"]


async def test_foreign_project_is_404(
    client: httpx.AsyncClient, headers: dict[str, str], worker: Worker, signup: Any
) -> None:
    pid = await text_project(client, headers, worker)
    stranger = await signup("b@example.com")
    resp = await client.post(f"{P}/{pid}/recommend", headers=stranger)
    assert resp.status_code == 404
    missing = await client.post(f"{P}/{uuid.uuid4()}/recommend", headers=headers)
    assert missing.status_code == 404


async def test_suggest_recommend_validation(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    url = f"{V}/suggest/recommend"
    profile = await ok(client, headers, "/suggest/profile", {"text": TEXT})
    for bad in (
        {},
        {"text": ""},
        {"text": TEXT, "doc_type": "memo"},
        {"profile": {**profile, "doc_type": "memo"}},
    ):
        resp = await client.post(url, json=bad, headers=headers)
        assert resp.status_code == 422, bad
    both = await ok(
        client,
        headers,
        "/suggest/recommend",
        {"text": "import os\n" * 40, "profile": {**profile, "doc_type": "legal"}},
    )
    assert both["primary"]["doc_type"] == "legal"  # the profile wins over the text
    assert both["profile"]["total_chars"] == len(TEXT)


async def test_recommending_again_refreshes_the_stored_picks(
    client: httpx.AsyncClient, headers: dict[str, str], worker: Worker, app: FastAPI
) -> None:
    pid = await text_project(client, headers, worker)
    assert (await client.post(f"{P}/{pid}/analyze", headers=headers)).status_code == 200
    async with app.state.sessionmaker() as session:
        row = await session.get(Project, uuid.UUID(pid))
        assert row is not None and row.analysis_result is not None
        stale = {**row.analysis_result["recommended_config"], "chunk_size": 111}
        row.analysis_result = {**row.analysis_result, "recommended_config": stale, "choices": None}
        await session.commit()

    changed = await ok(client, headers, f"/projects/{pid}/recommend", {"priority": "speed"})

    detail = (await client.get(f"{P}/{pid}", headers=headers)).json()
    stored = detail["analysis_result"]
    assert detail["analysis_outdated"] is False
    assert stored["recommendation"]["priority"] == "speed"
    chunking = changed["stages"]["chunking"]["primary"]["params"]
    assert stored["recommended_config"]["chunk_size"] == chunking["chunk_size"]
    assert stored["choices"]["chunking"] == {
        k: chunking[k] for k in ("method", "chunk_size", "overlap")
    }


async def test_a_stored_analysis_of_an_old_shape_is_left_out(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    worker: Worker,
    app: FastAPI,
    caplog: pytest.LogCaptureFixture,
) -> None:
    pid = await text_project(client, headers, worker)
    secret = "OLD-SHAPE-VALUE"
    async with app.state.sessionmaker() as session:
        row = await session.get(Project, uuid.UUID(pid))
        assert row is not None
        row.analysis_result = {"document_type": secret, "recommendation": {"stages": [secret]}}
        row.content_profile = {"sample_queries": [secret]}
        await session.commit()

    resp = await client.get(f"{P}/{pid}", headers=headers)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["analysis_result"], body["content_profile"]) == (None, None)
    assert body["analysis_outdated"] is True
    assert pid in caplog.text and secret not in caplog.text


async def test_vocabulary_has_upload_limits_file_types_and_models(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    body = (await client.get(f"{V}/vocabulary", headers=headers)).json()
    assert body["limits"] == {
        "max_upload_mb": 100,
        "zip_max_total_mb": 500,
        "zip_max_entries": 1000,
    }
    assert body["file_types"][".md"] == "md" and ".doc" not in body["file_types"]
    assert body["llm"] == {"configured": False, "default_model": None, "models": []}
