"""Review A4 against a real database: who grades a run, what it reads, what it costs and what is
ranked, averaged and stored.

covers: F-EVL-09, F-EVL-01, F-EVL-02, F-EVL-04, F-EVL-11
"""

import dataclasses
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

import evalkit
from evalkit import P
from retrivex.config import Settings
from retrivex.evaluation.prompts import parse_verify_claim_prompt
from retrivex.generation.prompts import parse_answer_prompt
from retrivex.jobs.worker import Worker
from retrivex.main import create_app
from retrivex.providers.llm.base import LLMTask, Message, RawCompletion
from retrivex.providers.llm.fake import FakeLLM
from retrivex.services import evaluation_service

E = "/api/v1/evaluations"
HYBRID = {"retrieval": {"method": "hybrid", "top_k": 5}}
GENERATE = {**HYBRID, "generation": {}, "judge": True}
GRADING_TASKS = (LLMTask.EXTRACT_CLAIMS, LLMTask.VERIFY_CLAIM, LLMTask.JUDGE_ANSWER)


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return evalkit.make_settings(database_url, tmp_path / "uploads")


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def worker(app: FastAPI, settings: Settings) -> Worker:
    return evalkit.make_worker(app, settings)


@dataclasses.dataclass
class Call:
    task: LLMTask
    model: str
    messages: list[Message]


class Spy:
    """Every call to the offline model; `price` sets what a call of a task costs."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[Call] = []
        self.price: dict[LLMTask, float | None] = {}
        self.default_price: float | None = 0.0
        self.replies: dict[LLMTask, str] = {}
        real = FakeLLM._complete

        async def complete(
            llm: FakeLLM, messages: list[Message], *, task: LLMTask, model: str, **kwargs: Any
        ) -> RawCompletion:
            self.calls.append(Call(task, model, messages))
            raw = await real(llm, messages, task=task, model=model, **kwargs)
            return dataclasses.replace(
                raw,
                text=self.replies.get(task, raw.text),
                cost_usd=self.price.get(task, self.default_price),
            )

        monkeypatch.setattr(FakeLLM, "_complete", complete)

    def of(self, *tasks: LLMTask) -> list[Call]:
        return [c for c in self.calls if c.task in tasks]


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> Spy:
    return Spy(monkeypatch)


@pytest.fixture
async def account(signup):  # type: ignore[no-untyped-def]
    return await signup()


async def sample(
    client: httpx.AsyncClient,
    worker: Worker,
    h: dict[str, str],
    items: list[dict[str, Any]] | None = None,
) -> tuple[str, str]:
    pid = await evalkit.make_project(client, h, worker)
    return pid, await evalkit.make_dataset(client, h, pid, items)


async def evaluate(
    client: httpx.AsyncClient,
    worker: Worker,
    h: dict[str, str],
    pid: str,
    did: str,
    **fields: Any,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    created = await client.post(E, json={"project_id": pid, "dataset_id": did, **fields}, headers=h)
    assert created.status_code == 202, created.text
    await worker.run_until_idle()
    run = (await client.get(f"{E}/{created.json()['id']}", headers=h)).json()
    page = await client.get(f"{E}/{run['id']}/results", params={"per_page": 100}, headers=h)
    return run, page.json()["items"]


def few(answerable: int = 2) -> list[dict[str, Any]]:
    return evalkit.golden_lines(answerable)


# -- A4-1, A4-4: one grader and one relevancy embedder ---------------------------------------------


async def test_relevancy_is_scored_with_the_projects_embedding_model(
    client: httpx.AsyncClient, worker: Worker, account, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    h = account
    pid, did = await sample(client, worker, h, few())
    chunked = await client.post(
        f"{P}/{pid}/chunk",
        json={"config": evalkit.CHUNKING, "embedding_model": "retrivex-hash-768", "force": True},
        headers=h,
    )
    assert chunked.status_code == 202, chunked.text
    await worker.run_until_idle()
    built: list[str] = []
    real = evaluation_service.get_embedder

    def record(model_id: str, settings: Settings) -> Any:
        built.append(model_id)
        return real(model_id, settings)

    monkeypatch.setattr(evaluation_service, "get_embedder", record)
    # The comparison retrieves with another model; relevancy still has one scale.
    other = {**GENERATE, "retrieval": {"method": "keyword", "embedding_model": "retrivex-hash-384"}}
    run, rows = await evaluate(
        client, worker, h, pid, did, config=GENERATE, comparison_config=other
    )
    assert run["status"] == "completed", run
    assert built == ["retrivex-hash-768"]
    grading = run["summary"]["grading"]
    assert grading["embedding_model"] == "retrivex-hash-768"
    assert grading["llm_provider"] == "fake" and grading["llm_model"] == "fake"
    assert all(r["providers"]["relevancy_embedding"] == "retrivex" for r in rows)


@pytest.mark.parametrize("requested", [None, "grader-x"])
async def test_both_sides_of_a_comparison_have_one_grader(
    client: httpx.AsyncClient, worker: Worker, account, spy: Spy, requested: str | None
) -> None:  # type: ignore[no-untyped-def]
    h = account
    pid, did = await sample(client, worker, h, few())
    a = {**GENERATE, "generation": {"model": "writer-a"}}
    b = {**GENERATE, "generation": {"model": "writer-b"}}
    extra = {"grader_model": requested} if requested else {}
    run, _ = await evaluate(client, worker, h, pid, did, config=a, comparison_config=b, **extra)
    assert run["status"] == "completed", run
    assert {c.model for c in spy.of(LLMTask.ANSWER)} == {"writer-a", "writer-b"}
    graded = spy.of(*GRADING_TASKS)
    assert {c.task for c in graded} == set(GRADING_TASKS)
    assert {c.model for c in graded} == {requested or "fake"}
    assert run["summary"]["grading"]["llm_model"] == (requested or "fake")


async def test_a_grader_without_generation_is_refused(
    client: httpx.AsyncClient, worker: Worker, account
) -> None:  # type: ignore[no-untyped-def]
    h = account
    pid, did = await sample(client, worker, h, few())
    resp = await client.post(
        E,
        json={"project_id": pid, "dataset_id": did, "config": HYBRID, "grader_model": "g"},
        headers=h,
    )
    assert resp.status_code == 422 and "generation" in resp.text, resp.text


# -- A4-3: the claim metrics read what the answer model read ---------------------------------------

FILLER = "The handbook describes ordinary office routines in general terms. " * 11
FACT = "The vault combination is seven four two nine."


async def test_a_fact_past_the_cut_is_not_supported(
    client: httpx.AsyncClient, worker: Worker, account, spy: Spy
) -> None:  # type: ignore[no-untyped-def]
    h = account
    pid = (await client.post(P, json={"name": "cut"}, headers=h)).json()["id"]
    upload = await client.post(
        f"{P}/{pid}/documents", files={"file": ("vault.txt", (FILLER + FACT).encode())}, headers=h
    )
    assert upload.status_code == 201, upload.text
    await worker.run_until_idle()
    chunking = {"method": "recursive", "chunk_size": 2000, "overlap": 0}
    await client.post(f"{P}/{pid}/chunk", json={"config": chunking}, headers=h)
    await worker.run_until_idle()
    item = {
        "id": "vault",
        "group": "g",
        "question": "What is the vault combination?",
        "answer": FACT,
        "evidence": [FACT],
        "doc": "vault.txt",
    }
    did = await evalkit.make_dataset(client, h, pid, [item])
    run, rows = await evaluate(client, worker, h, pid, did, config=GENERATE)
    assert run["status"] == "completed", run
    assert rows[0]["scores"]["context_recall"] == 0.0, rows[0]
    answered = parse_answer_prompt(spy.of(LLMTask.ANSWER)[0].messages[-1].content)
    assert answered is not None
    sent = [passage for _, passage in answered[1]]
    assert all(len(p) <= 600 and FACT not in p for p in sent)
    for call in spy.of(LLMTask.VERIFY_CLAIM):
        assert parse_verify_claim_prompt(call.messages[-1].content)[1] == sent


# -- A4-5: what the metrics cost -------------------------------------------------------------------


async def test_metric_calls_are_part_of_the_cost(
    client: httpx.AsyncClient, worker: Worker, account, spy: Spy
) -> None:  # type: ignore[no-untyped-def]
    h = account
    pid, did = await sample(client, worker, h, few())
    spy.default_price = 0.01
    run, rows = await evaluate(client, worker, h, pid, did, config=GENERATE)
    assert run["status"] == "completed", run
    assert spy.of(LLMTask.VERIFY_CLAIM)
    assert sum(r["cost_usd"] for r in rows) == pytest.approx(0.01 * len(spy.calls))
    assert run["total_cost_usd"] == pytest.approx(0.01 * len(spy.calls))


async def test_an_unknown_metric_cost_stays_unknown(
    client: httpx.AsyncClient, worker: Worker, account, spy: Spy
) -> None:  # type: ignore[no-untyped-def]
    h = account
    pid, did = await sample(client, worker, h, few())
    spy.default_price = 0.01
    spy.price[LLMTask.VERIFY_CLAIM] = None
    run, rows = await evaluate(client, worker, h, pid, did, config=GENERATE)
    assert run["status"] == "completed", run
    assert [r["cost_usd"] for r in rows] == [None] * len(rows)
    assert run["total_cost_usd"] is None
    assert run["summary"]["unpriced_items"] == len(rows)


# -- A4-6: unanswerable items are averaged apart ---------------------------------------------------


async def test_unanswerable_items_are_not_in_the_means(
    client: httpx.AsyncClient, worker: Worker, account
) -> None:  # type: ignore[no-untyped-def]
    h = account
    pid, did = await sample(client, worker, h, few())
    run, rows = await evaluate(client, worker, h, pid, did, config=GENERATE)
    assert run["status"] == "completed", run
    answerable = [r for r in rows if r["metrics"].get("answerable") is not False]
    others = [r for r in rows if r["metrics"].get("answerable") is False]
    assert len(answerable) == 2 and len(others) == 1
    name = "judge_relevance"
    mean = sum(r["scores"][name] for r in answerable) / len(answerable)
    assert run["aggregate_scores"][name] == round(mean, 4)
    assert run["summary"]["metric_items"]["primary"][name] == 2
    assert run["summary"]["unanswerable_metric_items"]["primary"][name] == 1
    assert run["summary"]["unanswerable_scores"]["primary"][name] == others[0]["scores"][name]


# -- A4-7: what is ranked --------------------------------------------------------------------------


async def test_at_10_is_ranked_over_ten_while_the_answer_keeps_top_k(
    client: httpx.AsyncClient, worker: Worker, account, spy: Spy
) -> None:  # type: ignore[no-untyped-def]
    h = account
    pid, did = await sample(client, worker, h, few(8))
    shallow = {**GENERATE, "retrieval": {"method": "hybrid", "top_k": 3}}
    deep = {**HYBRID, "retrieval": {"method": "hybrid", "top_k": 10}}
    run, rows = await evaluate(client, worker, h, pid, did, config=shallow, comparison_config=deep)
    assert run["status"] == "completed", run
    primary = [r for r in rows if r["side"] == "primary"]
    other = [r for r in rows if r["side"] == "comparison"]
    for mine, theirs in zip(primary, other, strict=True):
        assert mine["retrieved_chunk_ids"] == theirs["retrieved_chunk_ids"][:3]
        assert all(rank <= 3 for rank in mine["relevant_ranks"])
        for name in ("hit@10", "mrr@10", "ndcg@10", "hit@5"):
            assert mine["scores"].get(name) == theirs["scores"].get(name), name
    assert run["summary"]["ranked_depth"] == {"primary": 10, "comparison": 10}
    for call in spy.of(LLMTask.ANSWER):
        parsed = parse_answer_prompt(call.messages[-1].content)
        assert parsed is not None and len(parsed[1]) == 3


@pytest.mark.parametrize(
    "config",
    [
        {"retrieval": {"method": "sentence_window", "top_k": 5}},
        {"retrieval": {"method": "hybrid", "top_k": 5}, "rerank": {"method": "lost_in_middle"}},
        {
            "retrieval": {"method": "hybrid"},
            "rerank": {
                "method": "cascade",
                "parameters": {"stages": [{"method": "bm25", "keep": 5}]},
            },
        },
    ],
    ids=["sentence_window", "lost_in_middle", "cascade-keeps-5"],
)
async def test_a_depth_that_cannot_be_reached_has_no_figure(
    client: httpx.AsyncClient, worker: Worker, account, config: dict[str, Any]
) -> None:  # type: ignore[no-untyped-def]
    h = account
    pid, did = await sample(client, worker, h, few())
    run, rows = await evaluate(client, worker, h, pid, did, config=config)
    assert run["status"] == "completed", run
    assert "hit@5" in run["aggregate_scores"]
    assert not [name for name in run["aggregate_scores"] if name.endswith("@10")]
    assert all(len(r["retrieved_chunk_ids"]) <= 5 for r in rows)


async def test_parents_ranked_to_ten_keep_the_configured_context(
    client: httpx.AsyncClient, worker: Worker, account, spy: Spy
) -> None:  # type: ignore[no-untyped-def]
    h = account
    pid, did = await sample(client, worker, h, few(8))
    retrieval = {"method": "parent_document", "top_k": 3, "parent_size": 1500}
    run, rows = await evaluate(
        client, worker, h, pid, did, config={**GENERATE, "retrieval": retrieval}
    )
    assert run["status"] == "completed", run
    assert "ndcg@10" in run["aggregate_scores"]
    answers = spy.of(LLMTask.ANSWER)
    for item, row, call in zip(evalkit.golden_lines(8), rows, answers, strict=True):
        plain = await client.post(
            f"{P}/{pid}/query", json={"query": item["question"], **retrieval}, headers=h
        )
        assert plain.status_code == 200, plain.text
        expected = [c["chunk_id"] for c in plain.json()["results"]]
        assert row["retrieved_chunk_ids"] == expected
        parsed = parse_answer_prompt(call.messages[-1].content)
        assert parsed is not None and len(parsed[1]) == len(expected)


async def test_a_reranker_ranks_ten_of_its_candidates(
    client: httpx.AsyncClient, worker: Worker, account
) -> None:  # type: ignore[no-untyped-def]
    h = account
    pid, did = await sample(client, worker, h, few())
    config = {"retrieval": {"method": "hybrid"}, "rerank": {"method": "bm25", "top_k": 3}}
    run, rows = await evaluate(client, worker, h, pid, did, config=config)
    assert run["status"] == "completed", run
    assert "ndcg@10" in run["aggregate_scores"]
    assert run["summary"]["ranked_depth"] == {"primary": 10}
    assert all(len(r["retrieved_chunk_ids"]) == 3 for r in rows)


# -- A4-9: the flags of a claim metric are kept ----------------------------------------------------


async def test_fallback_claims_and_truncation_are_stored_and_counted(
    client: httpx.AsyncClient, worker: Worker, account, spy: Spy
) -> None:  # type: ignore[no-untyped-def]
    h = account
    pid, did = await sample(client, worker, h, few())
    spy.replies[LLMTask.EXTRACT_CLAIMS] = "not json"
    run, rows = await evaluate(client, worker, h, pid, did, config=GENERATE)
    assert run["status"] == "completed", run
    assert all(r["metrics"]["claim_source"]["faithfulness"] == "fallback" for r in rows)
    assert run["summary"]["claim_fallback_items"] == {"primary": len(rows)}
    assert run["summary"]["claims_truncated_items"] == {"primary": 0}

    spy.replies[LLMTask.EXTRACT_CLAIMS] = "[" + ",".join(['"x"'] * 41) + "]"
    run, rows = await evaluate(client, worker, h, pid, did, config=GENERATE)
    assert all("faithfulness" in r["metrics"]["claims_truncated"] for r in rows)
    assert run["summary"]["claims_truncated_items"] == {"primary": len(rows)}


# -- A4-11: an over-long item is its own error -----------------------------------------------------


async def test_an_over_long_item_is_an_item_error_found_before_the_answer(
    client: httpx.AsyncClient, worker: Worker, account, spy: Spy
) -> None:  # type: ignore[no-untyped-def]
    h = account
    items = few()
    items[0] = {**items[0], "question": "why " * 6000}
    pid, did = await sample(client, worker, h, items)
    run, rows = await evaluate(client, worker, h, pid, did, config=GENERATE)
    assert run["status"] == "completed", run
    assert run["summary"]["error_items"] == {"primary": 1}
    bad = [r for r in rows if r["status"] == "error"]
    assert len(bad) == 1 and "question" in bad[0]["error"] and "why why" not in bad[0]["error"]
    assert bad[0]["cost_usd"] == 0.0
    assert len(spy.of(LLMTask.ANSWER)) == len(rows) - 1
