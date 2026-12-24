"""Review A7 against a real database: what the unit tests cannot show.

covers: X-BEN-01, X-BEN-02, X-BEN-03, F-EVL-09, F-PRJ-04, F-ANL-05, X-JOB-01
"""

import asyncio
import dataclasses
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio.from_thread
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

import evalkit
from evalkit import P
from retrivex.analysis import service as analysis_service
from retrivex.bench import report, synth
from retrivex.bench import sweep as sweep_module
from retrivex.config import Settings
from retrivex.db.models.document import Document
from retrivex.db.models.job import Job
from retrivex.db.models.project import Project
from retrivex.jobs import queue
from retrivex.jobs.worker import JobContext, Worker
from retrivex.main import create_app
from retrivex.providers.errors import ProviderError
from retrivex.providers.llm.base import LLMResult, LLMTask
from retrivex.providers.llm.fake import FakeLLM
from retrivex.recommend import selector_llm
from retrivex.rerank import registry
from retrivex.rerank.base import RerankerUnavailable
from retrivex.services import call_estimates, query_service
from retrivex.usage import cap_reached

E = "/api/v1/evaluations"
D = "/api/v1/datasets"

SWEEP = {
    "chunkers": [{"method": "recursive", "chunk_size": 512, "overlap": 50}],
    "retrievers": ["keyword"],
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


# -- finding 1 ---------------------------------------------------------------------------------


async def test_one_user_cannot_queue_a_second_benchmark(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
) -> None:
    h = await signup()
    pid = await evalkit.make_project(client, h, worker, chunk=False)
    did = await evalkit.make_dataset(client, h, pid)
    other = await signup("b@example.com")
    other_pid = await evalkit.make_project(client, other, worker, chunk=False)
    other_did = await evalkit.make_dataset(client, other, other_pid)
    url = f"{P}/{pid}/benchmarks"
    body = {"dataset_id": did, "sweep": SWEEP}

    big = {**SWEEP, "retrievers": ["keyword"] * 201}
    refused = await client.post(url, json={**body, "sweep": big}, headers=h)
    assert refused.status_code == 422

    first = await client.post(url, json=body, headers=h)
    assert first.status_code == 202, first.text
    second = await client.post(url, json=body, headers=h)
    assert second.status_code == 409, second.text
    assert second.json()["error"]["details"]["id"] == first.json()["job_id"]

    # the limit is per user
    theirs = await client.post(
        f"{P}/{other_pid}/benchmarks",
        json={"dataset_id": other_did, "sweep": SWEEP},
        headers=other,
    )
    assert theirs.status_code == 202, theirs.text

    # a finished benchmark frees the slot, and so does a cancelled one
    await worker.run_until_idle()
    again = await client.post(url, json=body, headers=h)
    assert again.status_code == 202, again.text
    cancelled = await client.post(f"/api/v1/jobs/{again.json()['job_id']}/cancel", headers=h)
    assert cancelled.status_code == 200, cancelled.text
    assert (await client.post(url, json=body, headers=h)).status_code == 202
    await worker.run_until_idle()


# -- helpers -----------------------------------------------------------------------------------

PORT = "The Acme server listens on port 7420 by default and logs every request it serves."
OTHER = "Bananas ripen faster beside apples, which is why the kitchen keeps them apart always."
ITEM = {
    "id": "port",
    "group": "md",
    "question": "Which port does the Acme server listen on?",
    "answer": "7420",
    "evidence": [PORT],
    "doc": "README.md",
}


async def upload(
    client: httpx.AsyncClient, h: dict[str, str], pid: str, name: str, text: str
) -> None:
    resp = await client.post(
        f"{P}/{pid}/documents", files={"file": (name, f"# Notes\n\n{text}\n".encode())}, headers=h
    )
    assert resp.status_code == 201, resp.text


async def project(
    client: httpx.AsyncClient,
    h: dict[str, str],
    worker: Worker,
    *files: tuple[str, str],
    chunk: bool = True,
) -> str:
    pid = str((await client.post(P, json={"name": "a7"}, headers=h)).json()["id"])
    for name, text in files:
        await upload(client, h, pid, name, text)
    await worker.run_until_idle()
    if chunk:
        resp = await client.post(f"{P}/{pid}/chunk", json={"config": evalkit.CHUNKING}, headers=h)
        assert resp.status_code == 202, resp.text
        await worker.run_until_idle()
    return pid


async def job_of(
    client: httpx.AsyncClient, h: dict[str, str], worker: Worker, resp: httpx.Response
) -> dict[str, Any]:
    assert resp.status_code == 202, resp.text
    await worker.run_until_idle()
    got = await client.get(f"/api/v1/jobs/{resp.json()['job_id']}", headers=h)
    return dict(got.json())


async def evaluate(
    client: httpx.AsyncClient,
    h: dict[str, str],
    worker: Worker,
    pid: str,
    did: str,
    **fields: Any,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    created = await client.post(E, json={"project_id": pid, "dataset_id": did, **fields}, headers=h)
    assert created.status_code == 202, created.text
    await worker.run_until_idle()
    eid = created.json()["id"]
    run = (await client.get(f"{E}/{eid}", headers=h)).json()
    page = await client.get(f"{E}/{eid}/results", params={"per_page": 100}, headers=h)
    return run, page.json()["items"]


def fail_llm(
    monkeypatch: pytest.MonkeyPatch,
    task: LLMTask,
    when: Callable[[str, int], bool] = lambda prompt, n: True,
    *,
    reply: str | None = None,
) -> None:
    """The fake model fails (or answers `reply`) on the calls of `task` that `when` picks."""
    real = FakeLLM.complete
    seen = {"n": 0}

    async def complete(self: FakeLLM, messages: Any, **kwargs: Any) -> LLMResult:
        result = None
        if kwargs.get("task") == task:
            seen["n"] += 1
            if when("\n".join(m.content for m in messages), seen["n"]):
                if reply is None:
                    raise ProviderError("stubbed outage", provider="fake", reason="timeout")
                result = await real(self, messages, **kwargs)
                return dataclasses.replace(result, text=reply)
        return await real(self, messages, **kwargs)

    monkeypatch.setattr(FakeLLM, "complete", complete)


def only_other_document(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every retrieved chunk belongs to another document of the same name."""
    real = query_service.run_query

    async def run_query(*args: Any, **kwargs: Any) -> Any:
        outcome = await real(*args, **kwargs)
        other = uuid.uuid4()
        names = dict.fromkeys([other], outcome.filenames[outcome.result.chunks[0].document_id])
        chunks = [c.with_(document_id=other) for c in outcome.result.chunks]
        result = dataclasses.replace(outcome.result, chunks=chunks)
        return dataclasses.replace(outcome, result=result, filenames=names)

    monkeypatch.setattr(query_service, "run_query", run_query)


# -- finding 3: documents that share a name ----------------------------------------------------


def refused(resp: httpx.Response) -> None:
    assert resp.status_code == 400, resp.text
    error = resp.json()["error"]
    assert "README.md" in error["message"], error
    assert error["details"]["reason"] == "ambiguous_document_name"


async def test_evidence_in_a_name_two_documents_share_is_refused(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
) -> None:
    h = await signup()
    pid = await project(client, h, worker, ("README.md", PORT), ("guide.md", OTHER))
    stored = await evalkit.make_dataset(client, h, pid, [ITEM])
    await upload(client, h, pid, "README.md", OTHER)
    await worker.run_until_idle()

    refused(await client.post(D, json={"name": "n", "project_id": pid, "items": [ITEM]}, headers=h))
    # a dataset stored before is still readable, and no run guesses which file it meant
    assert (await client.get(f"{D}/{stored}", headers=h)).status_code == 200
    refused(await client.post(E, json={"project_id": pid, "dataset_id": stored}, headers=h))
    refused(
        await client.post(
            f"{P}/{pid}/benchmarks", json={"dataset_id": stored, "sweep": SWEEP}, headers=h
        )
    )


async def test_a_name_that_turns_ambiguous_after_queueing_fails_the_run(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
) -> None:
    h = await signup()
    pid = await project(client, h, worker, ("README.md", PORT))
    did = await evalkit.make_dataset(client, h, pid, [ITEM])
    created = await client.post(E, json={"project_id": pid, "dataset_id": did}, headers=h)
    assert created.status_code == 202, created.text
    # processed by hand: the queue would run the evaluation first
    bench = await client.post(
        f"{P}/{pid}/benchmarks", json={"dataset_id": did, "sweep": SWEEP}, headers=h
    )
    assert bench.status_code == 202, bench.text
    async with worker.sessionmaker() as session:
        first = (
            await session.execute(select(Document).where(Document.project_id == uuid.UUID(pid)))
        ).scalar_one()
        session.add(
            Document(
                owner_id=first.owner_id,
                project_id=first.project_id,
                filename="copy",
                original_filename=first.original_filename,
                file_type=first.file_type,
                file_path="copy",
                status="ready",
                extracted_text=OTHER,
            )
        )
        await session.commit()
    await worker.run_until_idle()
    for url in (f"{E}/{created.json()['id']}", f"/api/v1/benchmarks/{bench.json()['id']}"):
        run = (await client.get(url, headers=h)).json()
        assert run["status"] == "failed" and "README.md" in run["error"], run


async def test_identical_copies_are_not_ambiguous(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
) -> None:
    h = await signup()
    pid = await project(client, h, worker, ("README.md", PORT), ("README.md", PORT))
    did = await evalkit.make_dataset(client, h, pid, [ITEM])
    run, rows = await evaluate(client, h, worker, pid, did)
    assert run["status"] == "completed" and rows[0]["scores"]["hit@1"] == 1.0, run


async def test_a_chunk_of_another_document_with_the_same_name_is_not_a_hit(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = await signup()
    pid = await project(client, h, worker, ("README.md", PORT))
    did = await evalkit.make_dataset(client, h, pid, [ITEM])
    only_other_document(monkeypatch)
    run, rows = await evaluate(client, h, worker, pid, did)
    assert run["status"] == "completed", run
    assert (rows[0]["scores"]["hit@5"], rows[0]["scores"]["recall@5"]) == (0.0, 0.0), rows[0]

    job = await job_of(client, h, worker, await client.post(f"{P}/{pid}/validate", headers=h))
    assert job["result"]["tests_run"] > 0 and job["result"]["hit_rate_at_5"] == 0.0, job


async def test_a_benchmark_keeps_both_documents_of_a_shared_name(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
) -> None:
    h = await signup()
    pid = await project(
        client, h, worker, ("README.md", PORT), ("notes.md", OTHER), ("notes.md", PORT + OTHER)
    )
    did = await evalkit.make_dataset(client, h, pid, [ITEM])
    resp = await client.post(
        f"{P}/{pid}/benchmarks", json={"dataset_id": did, "sweep": SWEEP}, headers=h
    )
    assert resp.status_code == 202, resp.text
    await worker.run_until_idle()
    run = (await client.get(f"/api/v1/benchmarks/{resp.json()['id']}", headers=h)).json()
    assert run["status"] == "completed", run
    assert run["summary"]["documents"] == 3
    # a sweep that names the shared file cannot say which one it means
    sweep = {**SWEEP, "documents": ["README.md", "notes.md"]}
    bad = await client.post(
        f"{P}/{pid}/benchmarks", json={"dataset_id": did, "sweep": sweep}, headers=h
    )
    assert bad.status_code == 400 and "notes.md" in bad.json()["error"]["message"], bad.text


async def test_synthesis_leaves_out_a_shared_name_and_says_so(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
) -> None:
    h = await signup()
    pid = await project(
        client, h, worker, ("README.md", PORT), ("README.md", OTHER), ("guide.md", PORT)
    )
    url = f"{P}/{pid}/datasets/synthesize"
    job = await job_of(client, h, worker, await client.post(url, json={"n": 5}, headers=h))
    assert job["status"] == "completed", job["error"]
    assert any("README.md" in e for e in job["result"]["errors"]), job["result"]
    dataset = (await client.get(f"{D}/{job['result']['dataset_id']}", headers=h)).json()
    assert {i["doc"] for i in dataset["items"]} == {"guide.md"}


# -- finding 4: degraded and failed steps are counted ------------------------------------------


@pytest.fixture
async def sample(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
) -> tuple[str, str, dict[str, str]]:
    """(project id, dataset id, headers): the sample corpus and three golden items."""
    h = await signup()
    pid = await evalkit.make_project(client, h, worker)
    did = await evalkit.make_dataset(client, h, pid, evalkit.golden_lines(3)[:3])
    return pid, did, h


HYBRID = {"retrieval": {"method": "hybrid", "top_k": 5}}


async def test_a_partly_failed_rerank_is_counted_on_its_side(
    client: httpx.AsyncClient, worker: Worker, sample: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, did, h = sample
    fail_llm(monkeypatch, LLMTask.RERANK_POINTWISE, lambda p, n: n % 2 == 0, reply="no idea")
    reranked = {**HYBRID, "rerank": {"method": "llm_pointwise", "top_k": 5}}
    run, rows = await evaluate(
        client, h, worker, pid, did, config=HYBRID, comparison_config=reranked
    )
    assert run["status"] == "completed", run
    assert run["summary"]["partial_rerank_items"] == {"primary": 0, "comparison": 3}
    bad = [r for r in rows if r["side"] == "comparison"]
    assert {r["metrics"]["rerank_status"] for r in bad} == {"partial"}
    assert all("could not be graded" in r["metrics"]["rerank_error"] for r in bad)


async def test_failed_augmentation_is_counted(
    client: httpx.AsyncClient, worker: Worker, sample: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, did, h = sample
    fail_llm(monkeypatch, LLMTask.HYDE)
    run, rows = await evaluate(
        client, h, worker, pid, did, config={"retrieval": {"method": "hyde"}}
    )
    assert run["status"] == "completed", run
    assert run["summary"]["degraded_items"] == {"primary": 3}
    assert {r["metrics"]["augmentation_status"] for r in rows} == {"failed"}


async def test_failed_answers_are_counted_and_uneven_metrics_named(
    client: httpx.AsyncClient, worker: Worker, sample: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, did, h = sample
    generating = {**HYBRID, "generation": {}, "judge": True}
    # the second answer call of the run fails: one item of the primary side only
    fail_llm(monkeypatch, LLMTask.ANSWER, lambda p, n: n == 2)
    run, _ = await evaluate(
        client, h, worker, pid, did, config=generating, comparison_config=generating
    )
    assert run["status"] == "completed", run
    summary = run["summary"]
    assert summary["unanswered_items"] == {"primary": 1, "comparison": 0}
    assert summary["unjudged_items"] == {"primary": 1, "comparison": 0}
    n = summary["metric_items"]
    assert n["primary"]["judge_relevance"] == 2 and n["comparison"]["judge_relevance"] == 3
    assert n["primary"]["hit@5"] == n["comparison"]["hit@5"] == 3
    assert "judge_relevance" in summary["uneven_metrics"]
    assert "hit@5" not in summary["uneven_metrics"]


# -- finding 5: a reranker's provider failure is the item's ------------------------------------


async def test_a_failed_rerank_call_is_an_error_on_that_item_only(
    client: httpx.AsyncClient, worker: Worker, sample: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, did, h = sample
    second = evalkit.golden_lines(3)[1]["question"]
    fail_llm(monkeypatch, LLMTask.RERANK_LISTWISE, lambda prompt, n: second in prompt)
    config = {**HYBRID, "rerank": {"method": "llm_listwise", "top_k": 5}}
    run, rows = await evaluate(client, h, worker, pid, did, config=config)
    assert run["status"] == "completed" and run["completed_queries"] == 3, run
    assert run["summary"]["error_items"] == {"primary": 1}
    assert [r["status"] for r in rows] == ["ok", "error", "ok"]
    assert "RerankerFailed" in rows[1]["error"]
    assert run["aggregate_scores"]["hit@5"] > 0


async def test_a_cascade_with_no_available_stage_stays_fatal(
    client: httpx.AsyncClient, worker: Worker, sample: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, did, h = sample

    def unavailable(*args: Any, **kwargs: Any) -> Any:
        raise RerankerUnavailable("not installed", cause="missing_extra")

    monkeypatch.setattr(registry, "CrossEncoderReranker", unavailable)
    cascade = {"method": "cascade", "parameters": {"stages": [{"method": "cross_encoder"}]}}
    run, rows = await evaluate(client, h, worker, pid, did, config={**HYBRID, "rerank": cascade})
    assert run["status"] == "failed" and rows == [], run


# -- finding 6: the estimate is the bound ------------------------------------------------------


async def test_the_synthesis_estimate_is_the_bound_on_model_calls(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = await signup()
    pid = await project(client, h, worker, ("guide.md", PORT), chunk=False)
    required: list[int] = []

    async def require(user_id: uuid.UUID, calls: int) -> None:
        required.append(calls)

    monkeypatch.setattr(app.state.usage, "require", require)
    monkeypatch.setattr(call_estimates, "paid_llm", lambda settings: 1)
    fail_llm(monkeypatch, LLMTask.SYNTH_QA)
    resp = await client.post(
        f"{P}/{pid}/datasets/synthesize", json={"n": 7, "mode": "llm"}, headers=h
    )
    assert resp.status_code == 202, resp.text
    assert required == [synth.max_llm_calls(7)]


# -- finding 7: the AI selection survives a rule analysis --------------------------------------


async def stored_analysis(client: httpx.AsyncClient, h: dict[str, str], pid: str) -> dict[str, Any]:
    return dict((await client.get(f"{P}/{pid}", headers=h)).json()["analysis_result"])


async def test_rule_analysis_keeps_the_ai_selection_and_shows_when_it_is_stale(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = await signup()
    pid = await project(client, h, worker, ("guide.md", PORT), chunk=False)
    rules = f"{P}/{pid}/analyze"
    # rules first, then the AI job
    assert (await client.post(rules, headers=h)).status_code == 200
    job = await job_of(client, h, worker, await client.post(f"{P}/{pid}/ai-analyze", headers=h))
    selection = job["result"]["selection"]
    assert selection["corpus_fingerprint"] == job["result"]["corpus_fingerprint"]
    # the AI job first, then rules
    assert (await client.post(rules, headers=h)).status_code == 200
    stored = await stored_analysis(client, h, pid)
    assert stored["ai_selection"] == selection
    assert stored["corpus_fingerprint"] == selection["corpus_fingerprint"]

    # an AI job that dies after its rule analysis leaves the old selection
    async def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(selector_llm, "select_pipeline", boom)
    job = await job_of(client, h, worker, await client.post(f"{P}/{pid}/ai-analyze", headers=h))
    assert job["status"] == "failed", job
    assert (await stored_analysis(client, h, pid))["ai_selection"] == selection

    await upload(client, h, pid, "more.md", OTHER)
    await worker.run_until_idle()
    assert (await client.post(rules, headers=h)).status_code == 200
    stored = await stored_analysis(client, h, pid)
    assert stored["ai_selection"] == selection
    assert stored["corpus_fingerprint"] != selection["corpus_fingerprint"]


async def test_a_selection_stored_while_the_rules_run_is_not_lost(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = await signup()
    pid = await project(client, h, worker, ("guide.md", PORT), chunk=False)
    real = analysis_service.analyze_sources

    async def meanwhile(*args: Any, **kwargs: Any) -> Any:
        result = await real(*args, **kwargs)
        async with worker.sessionmaker() as session:
            row = await session.get(Project, uuid.UUID(pid))
            assert row is not None
            row.analysis_result = {"ai_selection": {"source": "llm", "corpus_fingerprint": "f"}}
            await session.commit()
        return result

    monkeypatch.setattr(analysis_service, "analyze_sources", meanwhile)
    assert (await client.post(f"{P}/{pid}/analyze", headers=h)).status_code == 200
    assert (await stored_analysis(client, h, pid))["ai_selection"]["source"] == "llm"


# -- finding 8: one queued or running AI job per project and kind -------------------------------

AI_JOBS = [
    ("ai-analyze", None),
    ("datasets/synthesize", {"n": 2, "mode": "offline"}),
    ("validate", None),
]


@pytest.mark.parametrize(("route", "body"), AI_JOBS, ids=["ai-analyze", "synthesize", "validate"])
async def test_two_concurrent_requests_queue_one_job(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    body: dict[str, Any] | None,
) -> None:
    h = await signup()
    pid = await project(client, h, worker, ("README.md", PORT))
    other = await project(client, h, worker, ("README.md", OTHER))
    url = f"{P}/{pid}/{route}"
    real = queue.enqueue

    async def slow_enqueue(*args: Any, **kwargs: Any) -> Job:
        await asyncio.sleep(0.2)  # every request has made its check before the first job exists
        return await real(*args, **kwargs)

    monkeypatch.setattr(queue, "enqueue", slow_enqueue)

    got = await asyncio.gather(*(client.post(url, json=body, headers=h) for _ in range(5)))
    assert sorted(r.status_code for r in got) == [202, 409, 409, 409, 409]
    job_id = next(r for r in got if r.status_code == 202).json()["job_id"]
    for refused in (r for r in got if r.status_code == 409):
        assert refused.json()["error"]["details"] == {"resource": "job", "id": job_id}
    # per project, and free again once the job has ended
    assert (await client.post(f"{P}/{other}/{route}", json=body, headers=h)).status_code == 202
    await worker.run_until_idle()
    assert (await client.post(url, json=body, headers=h)).status_code == 202


# -- finding 9: a cancel after the last checkpoint stays a cancel --------------------------------


async def cancel_job(ctx: JobContext) -> None:
    async with ctx.sessionmaker() as session:
        job = await session.get(Job, ctx.job_id)
        assert job is not None
        await queue.cancel(session, job)


async def benchmark(
    client: httpx.AsyncClient,
    h: dict[str, str],
    pid: str,
    did: str,
    sweep: dict[str, Any] = SWEEP,
) -> dict[str, Any]:
    created = await client.post(
        f"{P}/{pid}/benchmarks", json={"dataset_id": did, "sweep": sweep}, headers=h
    )
    assert created.status_code == 202, created.text
    return dict(created.json())


async def test_a_cancel_after_the_last_item_is_not_overwritten(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = await signup()
    pid = await project(client, h, worker, ("README.md", PORT))
    did = await evalkit.make_dataset(client, h, pid, [ITEM])
    real = JobContext.set_progress

    async def set_progress(ctx: JobContext, progress: int, message: str | None = None) -> None:
        await real(ctx, progress, message)
        if message == "1/1":  # the last item is stored; only the final write is left
            await cancel_job(ctx)

    monkeypatch.setattr(JobContext, "set_progress", set_progress)
    run, rows = await evaluate(client, h, worker, pid, did)
    assert (run["status"], run["error"]) == ("failed", "Cancelled"), run
    assert len(rows) == 1
    job = (await client.get(f"/api/v1/jobs/{run['job_id']}", headers=h)).json()
    assert job["status"] == "cancelled"


async def test_a_cancel_while_the_benchmark_document_is_built_is_not_overwritten(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = await signup()
    pid = await project(client, h, worker, ("README.md", PORT), chunk=False)
    did = await evalkit.make_dataset(client, h, pid, [ITEM])
    created = await benchmark(client, h, pid, did)
    real = report.build_document

    async def cancel() -> None:
        async with sessions() as session:
            job = await session.get(Job, uuid.UUID(created["job_id"]))
            assert job is not None
            await queue.cancel(session, job)

    def build_document(*args: Any, **kwargs: Any) -> Any:
        anyio.from_thread.run(cancel)
        return real(*args, **kwargs)

    sessions = worker.sessionmaker
    monkeypatch.setattr(report, "build_document", build_document)
    await worker.run_until_idle()
    run = (await client.get(f"/api/v1/benchmarks/{created['id']}", headers=h)).json()
    assert (run["status"], run["error"]) == ("failed", "Cancelled"), run
    assert run["results"] is None


# -- finding 10: deleting a project cancels its jobs ---------------------------------------------


async def test_deleting_a_project_stops_its_sweep(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = await signup()
    pid = await project(client, h, worker, ("README.md", PORT), chunk=False)
    did = await evalkit.make_dataset(client, h, pid, [ITEM])
    sweep = {**SWEEP, "retrievers": ["keyword", "semantic", "hybrid"]}
    created = await benchmark(client, h, pid, did, sweep)
    loop = asyncio.get_running_loop()
    real = sweep_module._run_cell
    cells: list[str] = []

    async def run_cell(*args: Any) -> Any:
        cells.append(args[1].label)
        if len(cells) == 1:
            deleted = asyncio.run_coroutine_threadsafe(client.delete(f"{P}/{pid}", headers=h), loop)
            assert (await asyncio.wrap_future(deleted)).status_code == 200
        return await real(*args)

    monkeypatch.setattr(sweep_module, "_run_cell", run_cell)
    await worker.run_until_idle()
    assert len(cells) == 1, cells
    job = (await client.get(f"/api/v1/jobs/{created['job_id']}", headers=h)).json()
    assert job["status"] == "cancelled", job


async def test_deleting_a_project_cancels_every_job_of_it_and_no_other(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
) -> None:
    h = await signup()
    pid = await project(client, h, worker, ("README.md", PORT))
    other = await project(client, h, worker, ("README.md", OTHER))
    did = await evalkit.make_dataset(client, h, pid, [ITEM])

    async def queue_all(project_id: str) -> list[str]:
        ids = []
        for route, body in AI_JOBS:
            resp = await client.post(f"{P}/{project_id}/{route}", json=body, headers=h)
            assert resp.status_code == 202, resp.text
            ids.append(resp.json()["job_id"])
        return ids

    mine = await queue_all(pid)
    mine.append((await benchmark(client, h, pid, did))["job_id"])
    run = await client.post(E, json={"project_id": pid, "dataset_id": did}, headers=h)
    mine.append(run.json()["job_id"])
    chunk = await client.post(f"{P}/{pid}/chunk", json={"config": evalkit.CHUNKING}, headers=h)
    mine.append(chunk.json()["job_id"])
    await upload(client, h, pid, "late.md", OTHER)  # queues document.process
    theirs = await queue_all(other)

    assert (await client.delete(f"{P}/{pid}", headers=h)).status_code == 200

    async def statuses(ids: list[str]) -> set[str]:
        got = [await client.get(f"/api/v1/jobs/{i}", headers=h) for i in ids]
        return {r.json()["status"] for r in got}

    assert await statuses(mine) == {"cancelled"}
    assert await statuses(theirs) == {"queued"}
    jobs = (await client.get("/api/v1/jobs", params={"status": "queued"}, headers=h)).json()
    assert {j["id"] for j in jobs["items"]} == set(theirs)


# -- finding 12: the index changes while an evaluation runs --------------------------------------


@pytest.mark.parametrize("during", [1, 3], ids=["between items", "during the last item"])
async def test_a_run_whose_index_changed_is_not_completed(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
    during: int,
) -> None:
    h = await signup()
    pid = await project(client, h, worker, ("README.md", PORT), ("fruit.md", OTHER))
    items = [{**ITEM, "id": f"port-{n}"} for n in range(3)]
    did = await evalkit.make_dataset(client, h, pid, items)
    doomed = next(
        d["id"]
        for d in (await client.get(f"{P}/{pid}/documents", headers=h)).json()["items"]
        if d["original_filename"] == "fruit.md"
    )
    real = query_service.run_query
    calls: list[int] = []

    async def run_query(*args: Any, **kwargs: Any) -> Any:
        outcome = await real(*args, **kwargs)
        calls.append(1)
        if len(calls) == during:
            resp = await client.delete(f"/api/v1/documents/{doomed}", headers=h)
            assert resp.status_code == 200, resp.text
        return outcome

    monkeypatch.setattr(query_service, "run_query", run_query)
    run, rows = await evaluate(client, h, worker, pid, did)
    assert run["status"] == "failed", run
    assert "index changed" in run["error"]
    assert run["summary"]["index_changed"] is True
    assert not run["aggregate_scores"]
    assert len(rows) == len(calls) == during  # no call is paid for after the change is seen


# -- a spending cap reached while a benchmark indexes --------------------------------------------


async def test_a_benchmark_stopped_by_the_cap_while_indexing_says_so(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = await signup()
    pid = await project(client, h, worker, ("README.md", PORT), chunk=False)
    did = await evalkit.make_dataset(client, h, pid, [ITEM])
    created = await benchmark(client, h, pid, did)

    async def embed_documents(*args: Any) -> Any:
        raise cap_reached(2, 2, datetime.now(UTC))

    monkeypatch.setattr(sweep_module.EmbeddingCache, "embed_documents", embed_documents)
    await worker.run_until_idle()
    run = (await client.get(f"/api/v1/benchmarks/{created['id']}", headers=h)).json()
    assert run["status"] == "failed", run
    assert run["error"].startswith("AppError: Daily model-call cap reached"), run["error"]
    assert run["results"] is None
