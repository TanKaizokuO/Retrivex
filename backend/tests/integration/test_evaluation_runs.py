"""Stored evaluation runs: records, the evaluation.run job, results, comparison, failure, ownership.

covers: F-EVL-09, F-EVL-01, F-EVL-02, F-EVL-03, F-EVL-04, F-EVL-05, F-EVL-06
"""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

import evalkit
from evalkit import P
from retrivex.config import Settings
from retrivex.db.models.evaluation import Evaluation, EvaluationResult
from retrivex.jobs import queue
from retrivex.jobs.worker import Worker
from retrivex.main import create_app

E = "/api/v1/evaluations"
HYBRID = {"retrieval": {"method": "hybrid", "top_k": 5}}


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
    """(project id, dataset id, headers) of a chunked sample project with a golden dataset."""
    headers = await signup()
    pid = await evalkit.make_project(client, headers, worker)
    did = await evalkit.make_dataset(client, headers, pid)
    yield pid, did, headers


async def start(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    pid: str,
    did: str,
    **fields: Any,
) -> httpx.Response:
    body = {"project_id": pid, "dataset_id": did, **fields}
    return await client.post(E, json=body, headers=headers)


async def finish(
    client: httpx.AsyncClient, worker: Worker, headers: dict[str, str], resp: httpx.Response
) -> dict[str, Any]:
    assert resp.status_code == 202, resp.text
    await worker.run_until_idle()
    got = await client.get(f"{E}/{resp.json()['id']}", headers=headers)
    assert got.status_code == 200, got.text
    body: dict[str, Any] = got.json()
    return body


async def results(
    client: httpx.AsyncClient, headers: dict[str, str], eid: str, **params: Any
) -> dict[str, Any]:
    resp = await client.get(
        f"{E}/{eid}/results", params={"per_page": 100, **params}, headers=headers
    )
    assert resp.status_code == 200, resp.text
    body: dict[str, Any] = resp.json()
    return body


# -- the run -----------------------------------------------------------------------------------


async def test_evaluation_on_sample_project_completes_with_results(
    client: httpx.AsyncClient, worker: Worker, env
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-EVL-09, F-EVL-03, F-EVL-04, F-EVL-06
    pid, did, h = env
    created = await start(client, h, pid, did, name="first run", config=HYBRID)
    assert created.status_code == 202, created.text
    pending = created.json()
    assert pending["status"] == "pending" and pending["job_id"] and pending["progress"] == 0
    assert pending["total_queries"] == evalkit.ITEMS_USED + 1

    run = await finish(client, worker, h, created)
    n = evalkit.ITEMS_USED + 1
    assert run["status"] == "completed" and run["error"] is None, run
    assert (run["completed_queries"], run["total_queries"], run["progress"]) == (n, n, 100)
    assert run["started_at"] and run["completed_at"] and run["total_latency_ms"] >= 0
    scores = run["aggregate_scores"]
    for name in ("hit@1", "hit@5", "mrr@10", "ndcg@10", "recall@5", "context_precision"):
        assert 0.0 <= scores[name] <= 1.0, (name, scores)
    assert scores["hit@5"] > 0.5  # the sample corpus is easy for hybrid retrieval
    assert scores["hit@5"] >= scores["hit@1"]
    assert run["comparison_scores"] is None and run["delta"] is None
    summary = run["summary"]
    assert (summary["items"], summary["answerable"], summary["unanswerable"]) == (n, n - 1, 1)
    assert summary["unanswerable_top1_mean"] is not None
    assert summary["label_sources"] == {"curated": n}
    assert summary["unresolved_evidence"] == 0

    page = await results(client, h, run["id"])
    assert page["total"] == n and len(page["items"]) == n
    first = page["items"][0]
    assert first["side"] == "primary" and first["status"] == "ok"
    assert first["retrieved_chunk_ids"] and len(first["retrieved_chunk_ids"]) <= 5
    assert first["providers"]["embedding"] == "retrivex"
    assert first["generated_answer"] is None and first["expected_answer"]
    assert first["metrics"]["retrieval_status"] == "ok"
    for row in page["items"]:
        assert row["query"]
        assert all(1 <= rank <= 5 for rank in row["relevant_ranks"])
    unanswerable = page["items"][-1]
    assert unanswerable["scores"] == {} and unanswerable["metrics"]["answerable"] is False
    hits = [r["scores"]["hit@5"] for r in page["items"] if r["scores"]]
    assert round(sum(hits) / len(hits), 4) == scores["hit@5"]  # the aggregate is the item mean

    job = (await client.get(f"/api/v1/jobs/{run['job_id']}", headers=h)).json()
    assert job["status"] == "completed" and job["result"]["status"] == "completed"


async def test_results_are_paginated_in_creation_order(
    client: httpx.AsyncClient, worker: Worker, env
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-EVL-09
    pid, did, h = env
    run = await finish(client, worker, h, await start(client, h, pid, did, config=HYBRID))
    ids = [r["item_id"] for r in (await results(client, h, run["id"]))["items"]]
    assert len(ids) == len(set(ids)) == evalkit.ITEMS_USED + 1
    page2 = await results(client, h, run["id"], per_page=4, page=2)
    assert (page2["page"], page2["per_page"], page2["total"]) == (2, 4, len(ids))
    assert [r["item_id"] for r in page2["items"]] == ids[4:8]
    over = await client.get(f"{E}/{run['id']}/results", params={"per_page": 101}, headers=h)
    assert over.status_code == 422


async def test_generation_and_judge_scores_are_stored_with_providers(
    client: httpx.AsyncClient, worker: Worker, env
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-EVL-09, F-EVL-01, F-EVL-02, F-EVL-05, F-EVL-11
    pid, did, h = env
    config = {**HYBRID, "generation": {}, "judge": True}
    run = await finish(client, worker, h, await start(client, h, pid, did, config=config))
    assert run["status"] == "completed", run
    assert run["summary"]["generation"] == {"primary": True}
    page = await results(client, h, run["id"])
    row = next(r for r in page["items"] if r["scores"])
    assert row["generated_answer"] and row["providers"]["llm"] == "fake"
    assert row["providers"]["judge"] == "fake"
    for name in ("judge_relevance", "judge_faithfulness", "judge_completeness"):
        assert 1.0 <= row["scores"][name] <= 5.0
    assert "faithfulness" in row["scores"] and "answer_relevancy" in row["scores"]
    assert "context_recall" in row["scores"]  # golden items carry an expected answer
    assert row["metrics"]["answer_status"] == "ok" and row["metrics"]["judge_status"] == "ok"
    assert "judge_relevance" in run["aggregate_scores"]
    assert run["total_cost_usd"] >= 0.0


async def test_comparison_config_runs_on_the_same_items(
    client: httpx.AsyncClient, worker: Worker, env
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-EVL-09
    pid, did, h = env
    n = evalkit.ITEMS_USED + 1
    run = await finish(
        client,
        worker,
        h,
        await start(
            client,
            h,
            pid,
            did,
            config={"retrieval": {"method": "semantic", "top_k": 5}},
            comparison_config={"retrieval": {"method": "keyword", "top_k": 5}},
        ),
    )
    assert run["status"] == "completed", run
    assert run["total_queries"] == run["completed_queries"] == 2 * n
    assert run["comparison_scores"]["mrr@10"] is not None
    for name, value in run["delta"].items():
        assert value == round(run["comparison_scores"][name] - run["aggregate_scores"][name], 4)
    assert "mrr@10" in run["delta"]
    primary = await results(client, h, run["id"], side="primary")
    comparison = await results(client, h, run["id"], side="comparison")
    assert (primary["total"], comparison["total"]) == (n, n)
    assert [r["item_id"] for r in primary["items"]] == [r["item_id"] for r in comparison["items"]]
    assert (await results(client, h, run["id"]))["total"] == 2 * n


async def test_retrieval_only_run_is_labelled_so_in_the_summary(
    client: httpx.AsyncClient, worker: Worker, env
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-EVL-09
    pid, did, h = env
    run = await finish(client, worker, h, await start(client, h, pid, did, config=HYBRID))
    assert run["summary"]["generation"] == {"primary": False}
    assert "faithfulness" not in run["aggregate_scores"]


# -- failure ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("config", "needle"),
    [
        ({"retrieval": {"method": "no_such_method"}}, "no_such_method"),
        ({"retrieval": {"method": "hybrid", "embedding_model": "text-embedding-3-small"}}, "key"),
        ({"retrieval": {"method": "hybrid"}, "rerank": {"method": "no_such_reranker"}}, "reranker"),
    ],
)
async def test_failing_config_reaches_failed_with_an_error(
    client: httpx.AsyncClient, worker: Worker, env, config: dict[str, Any], needle: str
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-EVL-09
    pid, did, h = env
    run = await finish(client, worker, h, await start(client, h, pid, did, config=config))
    assert run["status"] == "failed", run
    assert run["error"] and needle.lower() in run["error"].lower(), run["error"]
    assert run["completed_at"] and run["aggregate_scores"] == {}
    job = (await client.get(f"/api/v1/jobs/{run['job_id']}", headers=h)).json()
    assert job["status"] == "failed" and job["error"]
    listed = await client.get(E, params={"status": "failed"}, headers=h)
    assert [r["id"] for r in listed.json()["items"]] == [run["id"]]


async def test_a_failing_comparison_config_fails_the_whole_run(
    client: httpx.AsyncClient, worker: Worker, env
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-EVL-09
    pid, did, h = env
    run = await finish(
        client,
        worker,
        h,
        await start(
            client,
            h,
            pid,
            did,
            config=HYBRID,
            comparison_config={"retrieval": {"method": "no_such_method"}},
        ),
    )
    assert run["status"] == "failed" and "no_such_method" in run["error"]


async def test_generation_without_a_configured_model_fails_before_any_item(
    client: httpx.AsyncClient, worker: Worker, env, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-EVL-09
    pid, did, h = env
    config = {**HYBRID, "generation": {"model": "m"}}
    from retrivex.providers.errors import ProviderUnavailable
    from retrivex.services import evaluation_service

    def unavailable(*args: Any, **kwargs: Any) -> Any:
        raise ProviderUnavailable("no model configured", reason="not_configured")

    monkeypatch.setattr(evaluation_service, "build_tools", unavailable)
    run = await finish(client, worker, h, await start(client, h, pid, did, config=config))
    assert run["status"] == "failed" and "no model configured" in run["error"]
    assert (await results(client, h, run["id"]))["total"] == 0


async def test_a_provider_failure_on_one_item_is_recorded_and_the_run_continues(
    client: httpx.AsyncClient, worker: Worker, env, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-EVL-09
    pid, did, h = env
    from retrivex.providers.errors import ProviderError
    from retrivex.services import query_service

    real = query_service.run_query
    calls = {"n": 0}

    async def flaky(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:
            raise ProviderError("embedding service timed out", provider="test", reason="timeout")
        return await real(*args, **kwargs)

    monkeypatch.setattr(query_service, "run_query", flaky)
    run = await finish(client, worker, h, await start(client, h, pid, did, config=HYBRID))
    n = evalkit.ITEMS_USED + 1
    assert run["status"] == "completed" and run["completed_queries"] == n
    assert run["summary"]["error_items"] == {"primary": 1}
    page = await results(client, h, run["id"])
    bad = [r for r in page["items"] if r["status"] == "error"]
    assert len(bad) == 1 and "timed out" in bad[0]["error"] and bad[0]["scores"] == {}
    answerable_ok = [r for r in page["items"] if r["status"] == "ok" and r["scores"]]
    assert len(answerable_ok) == n - 2  # one error, one unanswerable


async def test_unresolved_evidence_is_reported_and_scored_as_skipped(
    client: httpx.AsyncClient,
    signup,
    worker: Worker,
    env,  # type: ignore[no-untyped-def]
) -> None:
    # covers: F-EVL-09
    pid, _, h = env
    item = {
        "id": "x1",
        "group": "technical",
        "question": "Which port does the server use?",
        "answer": "7420",
        "evidence": ["This sentence is not in any document of the project at all"],
        "doc": "acme_vector_store_guide.md",
    }
    did = await evalkit.make_dataset(client, h, pid, [item, *evalkit.golden_lines(2)])
    run = await finish(client, worker, h, await start(client, h, pid, did, config=HYBRID))
    assert run["status"] == "completed"
    assert run["summary"]["unresolved_evidence"] == 1
    page = await results(client, h, run["id"])
    skipped = next(r for r in page["items"] if r["item_id"] == "x1")
    assert skipped["scores"] == {} and skipped["metrics"]["retrieval"] == "skipped"


# -- validation, ownership, lifecycle ------------------------------------------------------------


async def test_create_validation(
    client: httpx.AsyncClient,
    signup,
    worker: Worker,
    env,  # type: ignore[no-untyped-def]
) -> None:
    # covers: F-EVL-09
    pid, did, h = env
    # a name of 256 characters is rejected (spec scenario 3)
    assert (await start(client, h, pid, did, name="x" * 256)).status_code == 422
    assert (await start(client, h, pid, did, name="x" * 255)).status_code == 202
    # a judge needs generation; unknown keys are refused
    assert (await start(client, h, pid, did, config={"judge": True})).status_code == 422
    assert (await start(client, h, pid, did, config={"bogus": 1})).status_code == 422
    # camelCase keys mean the same as snake_case
    camel = await start(client, h, pid, did, config={"retrieval": {"topK": 3}})
    assert camel.status_code == 202 and camel.json()["config"]["retrieval"]["top_k"] == 3
    # missing resources are 404 (spec scenario 1)
    missing = "00000000-0000-4000-8000-000000000000"
    assert (await start(client, h, missing, did)).status_code == 404
    assert (await start(client, h, pid, missing)).status_code == 404
    # an empty dataset and a dataset of another project are 400
    empty = await client.post("/api/v1/datasets", json={"name": "empty"}, headers=h)
    assert (await start(client, h, pid, empty.json()["id"])).status_code == 400
    other = (await client.post(P, json={"name": "other"}, headers=h)).json()["id"]
    assert (await start(client, h, other, did)).status_code == 400
    # a project with no chunks cannot be evaluated
    free = await evalkit.make_dataset(client, h, None)
    assert (await start(client, h, other, free)).status_code == 400


async def test_other_users_cannot_see_or_use_a_run(
    client: httpx.AsyncClient,
    signup,
    worker: Worker,
    env,  # type: ignore[no-untyped-def]
) -> None:
    # covers: F-EVL-09, D1
    pid, did, h = env
    run = await finish(client, worker, h, await start(client, h, pid, did, config=HYBRID))
    other = await signup("b@example.com")
    for method, url in (
        ("GET", f"{E}/{run['id']}"),
        ("GET", f"{E}/{run['id']}/results"),
        ("DELETE", f"{E}/{run['id']}"),
    ):
        assert (await client.request(method, url, headers=other)).status_code == 404
    assert (await start(client, other, pid, did)).status_code == 404
    assert (await client.get(E, headers=other)).json()["total"] == 0
    assert (await client.get(E)).status_code == 401


async def test_list_filters_and_pagination(client: httpx.AsyncClient, worker: Worker, env) -> None:  # type: ignore[no-untyped-def]
    # covers: F-EVL-09
    pid, did, h = env
    first = await finish(client, worker, h, await start(client, h, pid, did, config=HYBRID))
    bad = await finish(
        client, worker, h, await start(client, h, pid, did, config={"retrieval": {"method": "zz"}})
    )
    queued = await start(client, h, pid, did, config=HYBRID)
    page = (await client.get(E, params={"per_page": 2}, headers=h)).json()
    assert (page["total"], page["page"], page["per_page"], len(page["items"])) == (3, 1, 2, 2)
    assert page["items"][0]["id"] == queued.json()["id"]  # newest first
    by_status = {
        s: [r["id"] for r in (await client.get(E, params={"status": s}, headers=h)).json()["items"]]
        for s in ("completed", "failed", "pending")
    }
    assert by_status == {
        "completed": [first["id"]],
        "failed": [bad["id"]],
        "pending": [queued.json()["id"]],
    }
    by_project = await client.get(E, params={"project_id": pid, "dataset_id": did}, headers=h)
    assert by_project.json()["total"] == 3
    none = await client.get(
        E, params={"project_id": "00000000-0000-4000-8000-000000000000"}, headers=h
    )
    assert none.json()["total"] == 0
    assert (await client.get(E, params={"status": "nope"}, headers=h)).status_code == 422
    assert (await client.get(E, params={"per_page": 101}, headers=h)).status_code == 422


async def test_delete_removes_results_and_cancels_a_queued_job(
    client: httpx.AsyncClient,
    worker: Worker,
    env,
    app: FastAPI,  # type: ignore[no-untyped-def]
) -> None:
    # covers: F-EVL-09
    pid, did, h = env
    run = await finish(client, worker, h, await start(client, h, pid, did, config=HYBRID))
    assert (await client.delete(f"{E}/{run['id']}", headers=h)).status_code == 200
    assert (await client.get(f"{E}/{run['id']}", headers=h)).status_code == 404
    async with app.state.sessionmaker() as session:
        left = (
            await session.execute(
                select(EvaluationResult).where(EvaluationResult.evaluation_id == run["id"])
            )
        ).all()
    assert left == []

    queued = await start(client, h, pid, did, config=HYBRID)
    job_id = queued.json()["job_id"]
    assert (await client.delete(f"{E}/{queued.json()['id']}", headers=h)).status_code == 200
    job = (await client.get(f"/api/v1/jobs/{job_id}", headers=h)).json()
    assert job["status"] == "cancelled"
    assert await worker.run_until_idle() == 0


async def test_deleting_the_dataset_keeps_the_run(
    client: httpx.AsyncClient, worker: Worker, env
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-EVL-09
    pid, did, h = env
    run = await finish(client, worker, h, await start(client, h, pid, did, config=HYBRID))
    assert (await client.delete(f"/api/v1/datasets/{did}", headers=h)).status_code == 200
    got = (await client.get(f"{E}/{run['id']}", headers=h)).json()
    assert got["dataset_id"] is None and got["status"] == "completed"


async def test_a_rerun_of_the_job_replaces_the_results(
    client: httpx.AsyncClient,
    worker: Worker,
    env,
    app: FastAPI,  # type: ignore[no-untyped-def]
) -> None:
    # covers: F-EVL-09
    pid, did, h = env
    run = await finish(client, worker, h, await start(client, h, pid, did, config=HYBRID))
    from retrivex.jobs import queue

    async with app.state.sessionmaker() as session:
        row = await session.get(Evaluation, run["id"])
        assert row is not None
        await queue.enqueue(
            session,
            owner_id=row.owner_id,
            kind="evaluation.run",
            payload={"evaluation_id": run["id"]},
        )
    assert await worker.run_until_idle() == 1
    again = (await client.get(f"{E}/{run['id']}", headers=h)).json()
    assert again["status"] == "completed" and again["completed_queries"] == run["completed_queries"]
    assert (await results(client, h, run["id"]))["total"] == run["completed_queries"]


async def test_a_cancelled_evaluation_stops_and_is_marked_failed(
    client: httpx.AsyncClient,
    worker: Worker,
    env,
    monkeypatch: pytest.MonkeyPatch,  # type: ignore[no-untyped-def]
) -> None:
    # covers: F-EVL-09, X-JOB-01
    pid, did, h = env
    from retrivex.jobs.worker import JobContext

    async def cancelled(self: JobContext) -> bool:
        return True

    monkeypatch.setattr(JobContext, "is_cancelled", cancelled)
    run = await finish(client, worker, h, await start(client, h, pid, did, config=HYBRID))
    assert run["status"] == "failed" and run["error"] == "Cancelled"
    assert (await results(client, h, run["id"]))["total"] == 0


async def test_a_run_whose_worker_dies_is_marked_failed(
    client: httpx.AsyncClient,
    worker: Worker,
    env,
    app: FastAPI,  # type: ignore[no-untyped-def]
) -> None:
    # covers: F-EVL-09, X-JOB-01
    pid, did, h = env
    created = await start(client, h, pid, did, config=HYBRID)
    async with app.state.sessionmaker() as session:
        job = await queue.claim(session, "dead-claim")
        assert job is not None
        job.heartbeat_at = datetime.now(UTC) - timedelta(minutes=2)
        await session.commit()
    await worker.requeue_stale()
    got = (await client.get(f"{E}/{created.json()['id']}", headers=h)).json()
    assert got["status"] == "failed" and "stopped before the run finished" in got["error"]


async def test_window_ndcg_uses_the_windows_a_ranking_can_hold(
    client: httpx.AsyncClient, worker: Worker, env
) -> None:  # type: ignore[no-untyped-def]
    """A parent as large as the document is one result, so it is the whole ideal: a ranking that
    has it first scores 1, however many chunks would have matched (review R1 left-over)."""
    pid, did, h = env
    config = {"retrieval": {"method": "parent_document", "top_k": 5, "parent_size": 100_000}}
    run = await finish(client, worker, h, await start(client, h, pid, did, config=config))
    assert run["status"] == "completed", run
    rows = (await results(client, h, run["id"]))["items"]
    scored = [r for r in rows if "ndcg@10" in r["scores"]]
    assert scored and all(r["metrics"]["relevant_chunks_in_index"] <= 1 for r in scored)
    first = [r for r in scored if r["relevant_ranks"] == [1]]
    assert first and all(r["scores"]["ndcg@10"] == 1.0 for r in first)
