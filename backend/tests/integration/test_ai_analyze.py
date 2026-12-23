"""AI analysis, explanation and retrieval self-test endpoints.

covers: F-ANL-06, F-REC-09, F-SUG-05, F-PRJ-04
"""

import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi import FastAPI

import evalkit
from retrivex.config import Settings
from retrivex.jobs.worker import Worker
from retrivex.main import create_app
from retrivex.providers.embeddings.hash import HashEmbedder
from retrivex.providers.errors import ProviderError
from retrivex.services import ai_analyze

V = "/api/v1"
P = f"{V}/projects"
PROFILE_TEXT = "Customers may return items within thirty days. A receipt is needed for a refund."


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


async def empty_project(client: httpx.AsyncClient, headers: dict[str, str]) -> str:
    return str((await client.post(P, json={"name": "empty"}, headers=headers)).json()["id"])


async def run_job(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    worker: Worker,
    path: str,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    resp = await client.post(f"{V}{path}", json=body, headers=headers)
    assert resp.status_code == 202, resp.text
    await worker.run_until_idle()
    job = (await client.get(f"{V}/jobs/{resp.json()['job_id']}", headers=headers)).json()
    assert job["status"] == "completed", job
    return dict(job["result"])


async def test_routes_need_a_user_and_hide_foreign_projects(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
) -> None:
    for path in ("/suggest/explain", f"/projects/{uuid.uuid4()}/validate"):
        assert (await client.post(f"{V}{path}", json={})).status_code == 401
    owner = await signup()
    other = await signup("b@example.com")
    pid = await empty_project(client, owner)
    for action in ("ai-analyze", "validate"):
        resp = await client.post(f"{P}/{pid}/{action}", headers=other)
        assert resp.status_code == 404, resp.text


async def test_ai_analyze_stores_the_result_and_keeps_a_history(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ai_analyze, "HISTORY_LIMIT", 2)
    pid = await evalkit.make_project(client, headers, worker, chunk=False)

    first = await run_job(client, headers, worker, f"/projects/{pid}/ai-analyze")
    assert first["status"] == "ok"
    assert first["skipped_documents"] == []
    assert (first["profile"]["source"], first["profile"]["provider"]) == ("llm", "fake")
    assert (first["selection"]["source"], first["selection"]["rejected"]) == ("llm", [])
    assert first["history_length"] == 1

    second = await run_job(
        client, headers, worker, f"/projects/{pid}/ai-analyze", {"budget": "free"}
    )
    third = await run_job(client, headers, worker, f"/projects/{pid}/ai-analyze")
    assert (second["history_length"], third["history_length"]) == (2, 2)

    project = (await client.get(f"{P}/{pid}", headers=headers)).json()
    history = project["content_profile"]["analysis_history"]
    assert [h["budget"] for h in history] == ["free", "free"]  # the third run inherits it
    assert set(history[-1]["primaries"]) == {"chunking", "retrieval", "reranking", "embedding"}
    assert project["content_profile"]["domain"]
    assert project["analysis_result"]["ai_selection"] == third["selection"]
    assert project["analysis_result"]["content_signals"]

    queries = (await client.get(f"{P}/{pid}/sample-queries", headers=headers)).json()["queries"]
    assert queries[0]["source"] == "ai_profile"


@respx.mock
async def test_ai_analyze_completes_with_the_fallback_when_the_model_replies_badly(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    worker: Worker,
) -> None:
    worker.settings = worker.settings.model_copy(
        update={
            "llm_provider": "openai_compat",
            "llm_base_url": "http://llm.test/v1",
            "allowed_llm_models": ["m"],  # the request names it, so the server must offer it
        }
    )
    respx.post("http://llm.test/v1/chat/completions").respond(
        json={"model": "m", "choices": [{"message": {"content": "not json"}}]}
    )
    pid = await empty_project(client, headers)
    for name, content in (("policy.txt", PROFILE_TEXT.encode()), ("blank.txt", b" \n ")):
        await client.post(f"{P}/{pid}/documents", files={"file": (name, content)}, headers=headers)
    await worker.run_until_idle()

    result = await run_job(client, headers, worker, f"/projects/{pid}/ai-analyze", {"model": "m"})
    assert result["profile"]["source"] == "fallback"
    assert result["selection"]["source"] == "fallback"
    assert result["selection"]["stages"]["chunking"]
    assert result["status"] == "partial"
    assert [s["filename"] for s in result["skipped_documents"]] == ["blank.txt"]


async def test_ai_analyze_of_a_project_without_documents_is_400(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    pid = await empty_project(client, headers)
    resp = await client.post(f"{P}/{pid}/ai-analyze", headers=headers)
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["details"]["reason"] == "no_documents"


async def test_explain_a_suggestion(client: httpx.AsyncClient, headers: dict[str, str]) -> None:
    suggested = (
        await client.post(f"{V}/suggest/recommend", json={"text": PROFILE_TEXT}, headers=headers)
    ).json()
    body = {"profile": suggested["profile"], "recommendation": suggested["primary"]}
    resp = await client.post(f"{V}/suggest/explain", json=body, headers=headers)
    assert resp.status_code == 200, resp.text
    result = resp.json()
    assert (result["source"], result["reason"], result["provider"]) == ("llm", None, "fake")
    assert result["explanation"]

    bad = {**body, "model": "gpt-4o"}
    assert (await client.post(f"{V}/suggest/explain", json=bad, headers=headers)).status_code == 422


async def test_model_routes_are_rate_limited(
    client: httpx.AsyncClient, headers: dict[str, str], app: FastAPI
) -> None:
    pid = await empty_project(client, headers)
    app.state.rate_limiter.limit = 1
    assert (await client.post(f"{P}/{pid}/validate", headers=headers)).status_code == 202
    for path in (f"/projects/{pid}/validate", f"/projects/{pid}/ai-analyze"):
        assert (await client.post(f"{V}{path}", headers=headers)).status_code == 429


async def test_validate_grades_the_sample_project(
    client: httpx.AsyncClient, headers: dict[str, str], worker: Worker
) -> None:
    pid = await evalkit.make_project(client, headers, worker)
    result = await run_job(client, headers, worker, f"/projects/{pid}/validate")
    assert result["status"] == "ok", result
    assert result["grade"] in ("A", "B", "C", "D")
    assert result["tests_run"] == 10
    assert result["source_chunks_found"] > 0
    assert result["hit_rate_at_5"] == result["source_chunks_found"] / 10
    assert result["embedding_provider"] == "retrivex"
    assert len(result["details"]) == 10


async def test_validate_without_anything_to_test(
    client: httpx.AsyncClient, headers: dict[str, str], worker: Worker
) -> None:
    pid = await empty_project(client, headers)
    result = await run_job(client, headers, worker, f"/projects/{pid}/validate")
    assert (result["status"], result["grade"], result["tests_run"]) == (
        "insufficient_data",
        None,
        0,
    )

    unchunked = await evalkit.make_project(client, headers, worker, chunk=False)
    result = await run_job(client, headers, worker, f"/projects/{unchunked}/validate")
    assert result["status"] == "insufficient_data"
    assert result["message"] == "No embedded chunks found"


async def test_validate_reports_embedding_errors(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pid = await evalkit.make_project(client, headers, worker)
    original = HashEmbedder.embed_query
    calls = 0

    async def flaky(self: HashEmbedder, text: str) -> list[float]:
        nonlocal calls
        calls += 1
        if calls <= 3:
            raise ProviderError("down", provider="hash", reason="timeout")
        return await original(self, text)

    monkeypatch.setattr(HashEmbedder, "embed_query", flaky)
    partial = await run_job(client, headers, worker, f"/projects/{pid}/validate")
    assert (partial["status"], partial["tests_run"], partial["tests_failed"]) == ("ok", 7, 3)
    assert partial["errors"] == [{"reason": "timeout", "count": 3}]

    async def broken(self: HashEmbedder, text: str) -> list[float]:
        raise ProviderError("down", provider="hash", reason="timeout")

    monkeypatch.setattr(HashEmbedder, "embed_query", broken)
    failed = await run_job(client, headers, worker, f"/projects/{pid}/validate")
    assert (failed["status"], failed["grade"], failed["tests_run"]) == ("error", None, 0)
    assert failed["errors"] == [{"reason": "timeout", "count": 10}]
