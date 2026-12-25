"""Benchmark runs stored in the database and the public benchmark summary.

covers: X-BEN-03, X-BEN-01, F-EVL-10
"""

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

import evalkit
from evalkit import P
from retrivex.config import Settings
from retrivex.jobs.worker import Worker
from retrivex.main import create_app

B = "/api/v1/benchmarks"
SWEEP = {
    "name": "mini",
    "chunkers": [{"method": "recursive", "chunk_size": 512, "overlap": 50}],
    "retrievers": ["semantic", "keyword"],
    "rerankers": ["none"],
}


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
async def env(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
) -> AsyncIterator[tuple[str, str, dict[str, str]]]:
    headers = await signup()
    pid = await evalkit.make_project(client, headers, worker, chunk=False)
    did = await evalkit.make_dataset(client, headers, pid)
    yield pid, did, headers


async def start(
    client: httpx.AsyncClient, headers: dict[str, str], pid: str, did: str, **fields: Any
) -> httpx.Response:
    return await client.post(
        f"{P}/{pid}/benchmarks", json={"dataset_id": did, **fields}, headers=headers
    )


async def finish(
    client: httpx.AsyncClient, worker: Worker, headers: dict[str, str], resp: httpx.Response
) -> dict[str, Any]:
    assert resp.status_code == 202, resp.text
    await worker.run_until_idle()
    got = await client.get(f"{B}/{resp.json()['id']}", headers=headers)
    assert got.status_code == 200, got.text
    body: dict[str, Any] = got.json()
    return body


async def test_benchmark_run_stores_the_results_document(
    client: httpx.AsyncClient, worker: Worker, env
) -> None:  # type: ignore[no-untyped-def]
    # covers: X-BEN-03
    pid, did, h = env
    created = await start(client, h, pid, did, name="mini sweep", sweep=SWEEP)
    assert created.status_code == 202, created.text
    pending = created.json()
    assert pending["status"] == "pending" and pending["job_id"] and pending["total_queries"] == 2

    run = await finish(client, worker, h, created)
    assert run["status"] == "completed" and run["error"] is None, run
    assert (run["progress"], run["completed_queries"], run["total_queries"]) == (100, 2, 2)
    assert run["sweep"]["name"] == "mini"
    doc = run["results"]
    assert doc["schema_version"] == 1 and doc["name"] == "mini"
    assert [c["retriever"]["name"] for c in doc["configs"]] == ["semantic", "keyword"]
    for cell in doc["configs"]:
        assert cell["status"] == "ok"
        assert 0.0 <= cell["metrics"]["mrr@10"] <= 1.0 and cell["metrics"]["hit@5"] > 0.3
    env_doc = doc["environment"]
    assert env_doc["llm_provider"] == "fake" and env_doc["label_source"] == "user-supplied"
    assert env_doc["golden_counts"]["total"] == evalkit.ITEMS_USED + 1
    assert len(env_doc["documents"]) == 9
    summary = run["summary"]
    assert summary["cells"] == 2 and summary["failed_cells"] == 0
    assert summary["best_config"]["id"] in {c["id"] for c in doc["configs"]}
    assert run["aggregate_scores"]["mrr@10"] == max(c["metrics"]["mrr@10"] for c in doc["configs"])

    job = (await client.get(f"/api/v1/jobs/{run['job_id']}", headers=h)).json()
    assert job["status"] == "completed" and job["result"]["cells"] == 2


async def test_default_sweep_runs_without_a_spec(
    client: httpx.AsyncClient, worker: Worker, env
) -> None:  # type: ignore[no-untyped-def]
    # covers: X-BEN-03
    pid, did, h = env
    run = await finish(client, worker, h, await start(client, h, pid, did))
    assert run["status"] == "completed", run
    assert run["summary"]["cells"] == 3
    assert {c["retriever"]["name"] for c in run["results"]["configs"]} == {
        "semantic",
        "keyword",
        "hybrid",
    }


async def test_a_failing_cell_is_reported_and_the_run_completes(
    client: httpx.AsyncClient, worker: Worker, env
) -> None:  # type: ignore[no-untyped-def]
    # covers: X-BEN-03
    pid, did, h = env
    sweep = {**SWEEP, "retrievers": ["semantic", "no_such_retriever"]}
    run = await finish(client, worker, h, await start(client, h, pid, did, sweep=sweep))
    assert run["status"] == "completed"
    assert run["summary"]["failed_cells"] == 1
    failed = [c for c in run["results"]["configs"] if c["status"] != "ok"]
    assert len(failed) == 1 and "no_such_retriever" in failed[0]["error"]


async def test_a_sweep_where_every_cell_fails_reaches_failed(
    client: httpx.AsyncClient, worker: Worker, env
) -> None:  # type: ignore[no-untyped-def]
    # covers: X-BEN-03
    pid, did, h = env
    sweep = {**SWEEP, "retrievers": ["no_such_retriever"]}
    run = await finish(client, worker, h, await start(client, h, pid, did, sweep=sweep))
    assert run["status"] == "failed" and "Every cell failed" in run["error"]
    job = (await client.get(f"/api/v1/jobs/{run['job_id']}", headers=h)).json()
    assert job["status"] == "failed"


async def test_list_get_and_ownership(
    client: httpx.AsyncClient,
    signup,
    worker: Worker,
    env,  # type: ignore[no-untyped-def]
) -> None:
    # covers: X-BEN-03, D1
    pid, did, h = env
    first = await finish(client, worker, h, await start(client, h, pid, did, sweep=SWEEP))
    second = await start(client, h, pid, did, sweep=SWEEP)
    page = (await client.get(f"{P}/{pid}/benchmarks", params={"per_page": 1}, headers=h)).json()
    assert (page["total"], page["per_page"], len(page["items"])) == (2, 1, 1)
    assert page["items"][0]["id"] == second.json()["id"] and "results" not in page["items"][0]
    assert first["id"] != second.json()["id"]

    other = await signup("b@example.com")
    assert (await client.get(f"{B}/{first['id']}", headers=other)).status_code == 404
    assert (await client.get(f"{P}/{pid}/benchmarks", headers=other)).status_code == 404
    assert (await start(client, other, pid, did)).status_code == 404
    assert (await client.get(f"{B}/{first['id']}")).status_code == 401
    # an evaluation id is not a benchmark id and the other way round
    ev = await client.post(
        "/api/v1/evaluations", json={"project_id": pid, "dataset_id": did}, headers=h
    )
    assert ev.status_code == 400  # the project has no chunks: not chunked in this fixture
    assert (await client.get("/api/v1/evaluations/" + first["id"], headers=h)).status_code == 404


async def test_create_validation(
    client: httpx.AsyncClient,
    worker: Worker,
    env,  # type: ignore[no-untyped-def]
) -> None:
    # covers: X-BEN-03, F-EVL-10
    pid, did, h = env
    # a dataset whose evidence is not in the project's documents is a 400, not a failed run
    bad = {
        "id": "x1",
        "group": "technical",
        "question": "Which port does the server use?",
        "evidence": ["This sentence is not in any document of the project at all"],
        "doc": "acme_vector_store_guide.md",
    }
    bad_id = await evalkit.make_dataset(client, h, pid, [bad])
    resp = await start(client, h, pid, bad_id)
    assert resp.status_code == 400 and "evidence" in resp.json()["error"]["message"]
    # an invalid sweep spec is a 422
    assert (await start(client, h, pid, did, sweep={"chunkers": []})).status_code == 422
    assert (await start(client, h, pid, did, sweep={**SWEEP, "bogus": 1})).status_code == 422
    # no documents, an empty dataset, another project's dataset
    empty_project = (await client.post(P, json={"name": "empty"}, headers=h)).json()["id"]
    assert (await start(client, h, empty_project, did)).status_code == 400
    empty = await client.post("/api/v1/datasets", json={"name": "empty"}, headers=h)
    assert (await start(client, h, pid, empty.json()["id"])).status_code == 400
    missing = "00000000-0000-4000-8000-000000000000"
    assert (await start(client, h, pid, missing)).status_code == 404
    assert (await start(client, h, missing, did)).status_code == 404


# -- /bench/summary -----------------------------------------------------------------------------


async def test_bench_summary_serves_the_committed_results_without_signing_in(
    client: httpx.AsyncClient,
) -> None:
    # covers: X-BEN-03
    resp = await client.get("/api/v1/bench/summary")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    committed = json.loads(
        (evalkit.ROOT / "bench" / "results" / "default" / "results.json").read_text()
    )
    assert body["name"] == committed["name"] and body["cells"] == len(committed["configs"])
    assert body["environment"]["label_source"].startswith("agent-curated")
    assert body["best"]["metrics"]["mrr@10"] == max(
        c["metrics"]["mrr@10"] for c in committed["configs"] if c["status"] == "ok"
    )
    assert body["configs"][0]["id"] == body["best"]["id"] and body["pareto_front"]


@pytest.fixture
def empty_results_dir(tmp_path: Path) -> Path:
    return tmp_path / "no-results"


@pytest.fixture
def broken_results_dir(tmp_path: Path) -> Path:
    path = tmp_path / "broken-results"
    path.mkdir()
    (path / "results.json").write_text("{not json")
    return path


async def _summary_status(database_url: str, results_dir: Path) -> tuple[int, dict[str, Any]]:
    settings = Settings(
        database_url=database_url, environment="test", bench_results_dir=str(results_dir)
    )
    app = create_app(settings)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        resp = await http.get("/api/v1/bench/summary")
    await app.state.engine.dispose()
    return resp.status_code, resp.json()


async def test_bench_summary_is_404_when_nothing_is_committed(
    database_url: str, empty_results_dir: Path
) -> None:
    # covers: X-BEN-03
    status, body = await _summary_status(database_url, empty_results_dir)
    assert status == 404 and body["error"]["code"] == "NOT_FOUND"


async def test_bench_summary_reports_unreadable_results(
    database_url: str, broken_results_dir: Path
) -> None:
    # covers: X-BEN-03
    status, body = await _summary_status(database_url, broken_results_dir)
    assert status == 500 and body["error"]["code"] == "INTERNAL_ERROR"


async def test_a_cancelled_benchmark_stops_and_is_marked_failed(
    client: httpx.AsyncClient,
    worker: Worker,
    env,
    monkeypatch: pytest.MonkeyPatch,  # type: ignore[no-untyped-def]
) -> None:
    # covers: X-BEN-03, X-JOB-01
    pid, did, h = env
    from retrivex.jobs.worker import JobContext

    async def cancelled(self: JobContext) -> bool:
        return True

    monkeypatch.setattr(JobContext, "is_cancelled", cancelled)
    run = await finish(client, worker, h, await start(client, h, pid, did, sweep=SWEEP))
    assert run["status"] == "failed" and run["error"] == "Cancelled"
    assert run["results"] is None


async def test_a_run_says_per_cell_whether_the_stub_scored_it(
    client: httpx.AsyncClient,
    worker: Worker,
    env,  # type: ignore[no-untyped-def]
) -> None:
    # covers: X-BEN-03
    pid, did, h = env
    sweep = {
        **SWEEP,
        "retrievers": [{"name": "hybrid"}],
        "rerankers": [{"name": "cascade"}, "bm25"],
    }
    run = await finish(client, worker, h, await start(client, h, pid, did, sweep=sweep))
    assert run["status"] == "completed", run["error"]
    cells = run["results"]["configs"]
    assert [c["stub_llm"] for c in cells] == [True, False]
    assert not any("llm_" in c["label"] for c in cells)
