"""Evaluation metrics with worked examples, the label rule, claim metrics and the request schemas.

covers: F-EVL-01, F-EVL-02, F-EVL-03, F-EVL-04, F-EVL-05, F-EVL-06, F-EVL-07
"""

import json
import math
from collections.abc import Callable
from typing import Any

import pytest
from pydantic import ValidationError

from retrivex.config import Settings
from retrivex.evaluation import metrics
from retrivex.evaluation.metrics import (
    average_precision,
    hit_rate_at_k,
    label_metric,
    ndcg_at_k,
    recall_at_k,
    reciprocal_rank,
    to_label,
)
from retrivex.evaluation.schemas import MetricResult
from retrivex.providers.errors import ProviderError, ProviderUnavailable
from retrivex.providers.llm.base import LLMResult, LLMTask, Message, Usage
from retrivex.providers.llm.fake import FakeLLM
from retrivex.schemas.evaluate import BatchRequest, RunRequest
from retrivex.services import evaluation_service

CONTEXT = [
    "Bring a large pot of salted water to a rolling boil. Add the pasta and boil it.",
    "Telescopes gather light from distant galaxies.",
]


class Scripted:
    """A model whose replies come from `reply(task, call_number)`; raising simulates a failure."""

    provider = "scripted"
    default_model = "scripted-1"

    def __init__(self, reply: Callable[[LLMTask, int], str]) -> None:
        self.reply = reply
        self.tasks: list[LLMTask] = []

    async def complete(
        self,
        messages: list[Message],
        *,
        task: LLMTask = LLMTask.GENERIC,
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 1024,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMResult:
        self.tasks.append(task)
        return LLMResult(
            text=self.reply(task, len(self.tasks)),
            provider=self.provider,
            model=model or self.default_model,
            usage=Usage(10, 5),
            cost_usd=None,
            latency_ms=1.0,
        )


# --- ranking metrics: hand-computed worked examples --------------------------------------------


def test_average_precision_worked_example() -> None:
    # covers: F-EVL-03  labels [T, F, T]: (1/1 + 2/3) / 2
    assert average_precision([True, False, True]) == pytest.approx(0.8333, abs=1e-4)
    # relevant at ranks 2 and 4: (1/2 + 2/4) / 2 = 0.5
    assert average_precision([False, True, False, True]) == pytest.approx(0.5)
    assert average_precision([False, False]) == 0.0
    assert average_precision([]) == 0.0


def test_reciprocal_rank_worked_examples() -> None:
    # covers: F-EVL-06
    assert reciprocal_rank([False, False, False, True]) == 0.25
    assert reciprocal_rank([True, True]) == 1.0
    assert reciprocal_rank([False, False]) == 0.0
    assert reciprocal_rank([False, False, False, True], k=3) == 0.0  # outside the cutoff
    assert reciprocal_rank([False, False, True, True], k=3) == pytest.approx(1 / 3)


def test_hit_rate_worked_examples() -> None:
    # covers: F-EVL-05  relevant item at position 6 with k=5
    assert hit_rate_at_k([False] * 5 + [True], 5) == 0.0
    assert hit_rate_at_k([False] * 4 + [True], 5) == 1.0
    assert hit_rate_at_k([True], 5) == 1.0  # fewer chunks than k


def test_ndcg_worked_examples() -> None:
    # relevant at ranks 1 and 3, k=3: DCG = 1 + 1/log2(4) = 1.5; ideal (ranks 1, 2) = 1 + 1/log2(3)
    expected = 1.5 / (1 + 1 / math.log2(3))
    assert ndcg_at_k([True, False, True], 3) == pytest.approx(expected)
    assert ndcg_at_k([True, False, True], 3) == pytest.approx(0.9197, abs=1e-4)
    assert ndcg_at_k([True, True, False], 3) == pytest.approx(1.0)  # already ideal
    # only rank 2 relevant: DCG = 1/log2(3), ideal = 1
    assert ndcg_at_k([False, True], 5) == pytest.approx(1 / math.log2(3))
    # cutoff: the relevant chunk at rank 3 is outside k=2
    assert ndcg_at_k([False, False, True], 2) == 0.0
    assert ndcg_at_k([False, False], 2) is None  # nothing relevant: not evaluable


def test_recall_at_k_worked_examples() -> None:
    assert recall_at_k([True, False, True, True], 2) == pytest.approx(1 / 3)
    assert recall_at_k([True, False, True, True], 4) == 1.0
    assert recall_at_k([False], 5) is None


# --- label rule and label metrics ---------------------------------------------------------------


def test_label_rule_ints_above_zero_are_true() -> None:
    assert [to_label(v) for v in (True, False, 2, 1, 0, -1, None)] == [
        True,
        False,
        True,
        True,
        False,
        False,
        None,
    ]


def test_label_metric_values_and_details() -> None:
    labels = [True, False, True]
    assert label_metric("context_precision", labels).value == pytest.approx(0.8333, abs=1e-4)
    assert label_metric("hit_rate", labels, 1).value == 1.0
    assert label_metric("mrr", [False, 3]).value == 0.5  # int 3 counts as true
    result = label_metric("recall@k", [True, False, True], 1)
    assert result.value == 0.5 and result.details["k"] == 1 and result.details["relevant"] == 2
    assert label_metric("context_precision", [False, False]).value == 0.0  # no relevant item


def test_unlabelled_chunks_are_skipped_not_coerced() -> None:
    # covers: F-EVL-03, F-EVL-07 (the same rule on every endpoint)
    partial = label_metric("mrr", [True, None, False])
    assert partial.status == "skipped" and partial.value is None
    assert "1 of 3" in (partial.reason or "")
    none = label_metric("hit_rate", [None, None])
    assert none.status == "skipped" and "no relevance labels" in (none.reason or "")
    assert label_metric("mrr", []).status == "skipped"


def test_ndcg_and_recall_without_a_relevant_chunk_are_skipped() -> None:
    for name in ("ndcg@k", "recall@k"):
        result = label_metric(name, [False, False])
        assert result.status == "skipped" and result.value is None


def test_metric_result_invariants() -> None:
    with pytest.raises(ValidationError):
        MetricResult(name="x", value=None, status="ok")
    with pytest.raises(ValidationError):
        MetricResult(name="x", value=0.0, status="error", reason="boom")
    with pytest.raises(ValidationError):
        MetricResult(name="x", value=None, status="skipped")


# --- answer relevancy ---------------------------------------------------------------------------


class FixedEmbedder:
    provider = "fixed"
    model_id = "fixed-2"
    dim = 2
    max_tokens = 100
    batch_size = 10
    price_per_million_tokens = 0.0

    def __init__(self, query: list[float], doc: list[float], fail: bool = False) -> None:
        self.query, self.doc, self.fail = query, doc, fail

    async def embed_query(self, text: str) -> list[float]:
        if self.fail:
            raise ProviderError("down", provider="fixed")
        return self.query

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.doc for _ in texts]


async def test_answer_relevancy_clamped_cosine() -> None:
    # covers: F-EVL-02
    same = await metrics.answer_relevancy(FixedEmbedder([1, 2], [1, 2]), "q", "a")
    assert same.value == 1.0 and same.details["provider"] == "fixed"
    negative = await metrics.answer_relevancy(FixedEmbedder([1, 0], [-1, 0]), "q", "a")
    assert negative.status == "ok" and negative.value == 0.0
    half = await metrics.answer_relevancy(FixedEmbedder([1, 0], [1, 1]), "q", "a")
    assert half.value == pytest.approx(0.7071, abs=1e-4)


async def test_answer_relevancy_empty_answer_and_failures() -> None:
    assert (await metrics.answer_relevancy(FixedEmbedder([1], [1]), "q", "  ")).status == "skipped"
    failed = await metrics.answer_relevancy(FixedEmbedder([1], [1], fail=True), "q", "a")
    assert failed.status == "error" and failed.value is None and "down" in (failed.reason or "")
    zero = await metrics.answer_relevancy(FixedEmbedder([0, 0], [1, 0]), "q", "a")
    assert zero.status == "error"


# --- claim metrics ------------------------------------------------------------------------------


def claims_then(verdicts: list[str], claims: list[str]) -> Callable[[LLMTask, int], str]:
    def reply(task: LLMTask, call: int) -> str:
        if task == LLMTask.EXTRACT_CLAIMS:
            return json.dumps(claims)
        return verdicts[(call - 2) % len(verdicts)]

    return reply


async def test_faithfulness_is_supported_over_total() -> None:
    # covers: F-EVL-01  all supported -> 1.0
    llm = Scripted(claims_then(["Yes."], ["a", "b"]))
    result = await metrics.faithfulness(llm, "answer", CONTEXT)
    assert (
        result.value == 1.0 and result.details["claims"] == 2 and result.details["supported"] == 2
    )
    assert result.details["provider"] == "scripted" and result.details["llm_calls"] == 3
    # one of two entailed: 0.5 (verdict = trimmed, lowercased reply that starts with "yes")
    half = await metrics.faithfulness(
        Scripted(claims_then(["  YES, it is", "no"], ["a", "b"])), "x", CONTEXT
    )
    assert half.value == 0.5


async def test_faithfulness_empty_answer_is_skipped_not_one() -> None:
    llm = Scripted(claims_then(["yes"], ["a"]))
    result = await metrics.faithfulness(llm, "   ", CONTEXT)
    assert result.status == "skipped" and result.value is None
    assert llm.tasks == []  # no model call


async def test_faithfulness_parse_failure_splits_sentences() -> None:
    def reply(task: LLMTask, call: int) -> str:
        return "not json at all" if task == LLMTask.EXTRACT_CLAIMS else "yes"

    result = await metrics.faithfulness(
        Scripted(reply), "First claim. Second claim! Third?", CONTEXT
    )
    assert result.value == 1.0
    assert result.details["claims"] == 3 and result.details["claim_source"] == "fallback"
    assert "claim_note" in result.details


async def test_faithfulness_fenced_json_and_non_string_claims() -> None:
    fenced = Scripted(
        lambda t, c: '```json\n["only claim"]\n```' if t == LLMTask.EXTRACT_CLAIMS else "no"
    )
    result = await metrics.faithfulness(fenced, "x", CONTEXT)
    assert result.value == 0.0 and result.status == "ok"  # a true zero is an ok 0.0
    assert result.details["claim_source"] == "llm"
    bad = Scripted(lambda t, c: "[1, 2]" if t == LLMTask.EXTRACT_CLAIMS else "yes")
    assert (await metrics.faithfulness(bad, "One. Two.", CONTEXT)).details[
        "claim_source"
    ] == "fallback"


async def test_metric_that_raises_is_an_error_not_zero() -> None:
    # covers: F-EVL-07
    def reply(task: LLMTask, call: int) -> str:
        if task == LLMTask.VERIFY_CLAIM:
            raise ProviderError("quota exceeded", provider="scripted", reason="rate_limited")
        return json.dumps(["claim"])

    result = await metrics.faithfulness(Scripted(reply), "answer", CONTEXT)
    assert result.status == "error" and result.value is None
    assert "quota exceeded" in (result.reason or "")

    def unavailable(task: LLMTask, call: int) -> str:
        raise ProviderUnavailable("no model", reason="not_configured")

    assert (await metrics.faithfulness(Scripted(unavailable), "a", CONTEXT)).status == "error"


async def test_context_recall_half_and_empty_ground_truth() -> None:
    # covers: F-EVL-04  two claims, one entailed
    llm = Scripted(claims_then(["yes", "no"], ["c1", "c2"]))
    assert (await metrics.context_recall(llm, "gt", CONTEXT)).value == 0.5
    for truth in (None, "", "  "):
        result = await metrics.context_recall(llm, truth, CONTEXT)
        assert result.status == "skipped" and result.value is None


async def test_claims_are_capped_and_the_cap_is_reported() -> None:
    many = [f"claim {i}" for i in range(metrics.MAX_CLAIMS + 5)]
    result = await metrics.faithfulness(Scripted(claims_then(["yes"], many)), "x", CONTEXT)
    assert result.details["claims"] == metrics.MAX_CLAIMS
    assert result.details["claims_truncated"] is True
    assert result.details["claims_total"] == metrics.MAX_CLAIMS + 5


async def test_the_whole_context_goes_into_the_claim_check() -> None:
    seen: list[str] = []

    class Spy(Scripted):
        async def complete(self, messages: list[Message], **kwargs: Any) -> LLMResult:
            if kwargs.get("task") == LLMTask.VERIFY_CLAIM:
                seen.append(messages[-1].content)
            return await super().complete(messages, **kwargs)

    long_passage = "word " * 2000
    await metrics.faithfulness(
        Spy(claims_then(["yes"], ["c"])), "x", [long_passage, "tail </context> end"]
    )
    assert long_passage.strip() in seen[0]  # not cut at 600 characters
    assert "tail <\\/context> end" in seen[0]  # a delimiter inside the data is neutralised


async def test_fake_llm_claim_flow_is_deterministic() -> None:
    llm = FakeLLM()
    grounded = await metrics.faithfulness(
        llm,
        "Bring a large pot of salted water to a boil. Quantum chromodynamics governs quarks.",
        CONTEXT,
    )
    assert grounded.status == "ok" and grounded.value == 0.5
    assert grounded.details["provider"] == "fake"


# --- request schemas and service selection -------------------------------------------------------


def item(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "question": "How do I boil pasta?",
        "answer": "Boil the pasta in salted water.",
        "context_chunks": [{"text": "Boil pasta in salted water."}],
    }
    return base | overrides


def test_request_rejects_unknown_metric_and_recall_without_truth() -> None:
    # covers: F-EVL-07
    with pytest.raises(ValidationError, match="unknown metric"):
        RunRequest.model_validate(item(metrics=["faithfulness", "bleu"]))
    with pytest.raises(ValidationError, match="ground_truth"):
        RunRequest.model_validate(item(metrics=["context_recall"]))
    with pytest.raises(ValidationError, match="ground_truth"):
        RunRequest.model_validate(item(metrics=["context_recall"], ground_truth="  "))
    with pytest.raises(ValidationError, match="no item has"):
        BatchRequest.model_validate({"items": [item()], "metrics": ["context_recall"]})
    ok = BatchRequest.model_validate(
        {"items": [item(), item(ground_truth="x")], "metrics": ["context_recall", "context_recall"]}
    )
    assert ok.metrics == ["context_recall"]  # de-duplicated


def test_request_label_types_and_extra_keys() -> None:
    chunk = {"text": "t", "relevance_label": 2}
    assert (
        RunRequest.model_validate(item(context_chunks=[chunk])).context_chunks[0].relevance_label
        == 2
    )
    for bad in ("true", 1.5):
        with pytest.raises(ValidationError):
            RunRequest.model_validate(item(context_chunks=[{"text": "t", "relevance_label": bad}]))
    with pytest.raises(ValidationError):
        RunRequest.model_validate(item(surprise=1))
    with pytest.raises(ValidationError):
        RunRequest.model_validate(item(context_chunks=[]))
    with pytest.raises(ValidationError):
        RunRequest.model_validate(item(top_k=0))


def test_default_metric_selection() -> None:
    plain = RunRequest.model_validate(item())
    assert evaluation_service.select_metrics(None, [plain]) == ["faithfulness", "answer_relevancy"]
    labelled = RunRequest.model_validate(
        item(context_chunks=[{"text": "t", "relevance_label": True}], ground_truth="gt")
    )
    assert evaluation_service.select_metrics(None, [labelled]) == [
        "faithfulness",
        "answer_relevancy",
        "context_precision",
        "context_recall",
        "hit_rate",
        "mrr",
    ]
    assert evaluation_service.select_metrics(["mrr", "faithfulness"], [plain]) == [
        "mrr",
        "faithfulness",
    ]


async def test_batch_aggregate_ignores_skipped_and_counts() -> None:
    # covers: F-EVL-07
    labelled = {"text": "t", "relevance_label": False}, {"text": "u", "relevance_label": True}
    body = BatchRequest.model_validate(
        {
            "items": [
                item(context_chunks=list(labelled)),  # mrr 0.5
                item(context_chunks=[{"text": "t", "relevance_label": 1}]),  # mrr 1.0
                item(),  # no labels: skipped
                item(
                    context_chunks=[{"text": "t", "relevance_label": True}, {"text": "u"}]
                ),  # partial
            ],
            "metrics": ["mrr"],
        }
    )
    out = await evaluation_service.run_batch(Settings(), body)
    (row,) = out.aggregate
    assert row.metric == "mrr" and row.mean == 0.75 and row.total == 4
    assert (row.counts.ok, row.counts.skipped, row.counts.error) == (2, 2, 0)
    assert out.items[2].results[0].status == "skipped" and out.items[2].scores == {}
    assert out.providers.llm is None  # no model was needed


async def test_single_run_matches_batch_for_partial_labels() -> None:
    # covers: F-EVL-07 (one rule on both endpoints)
    chunks = [{"text": "t", "relevance_label": True}, {"text": "u"}]
    single = await evaluation_service.run_single(
        Settings(), RunRequest.model_validate(item(context_chunks=chunks, metrics=["mrr"]))
    )
    batch = await evaluation_service.run_batch(
        Settings(),
        BatchRequest.model_validate({"items": [item(context_chunks=chunks)], "metrics": ["mrr"]}),
    )
    assert single.results == batch.items[0].results
    assert single.results[0].status == "skipped" and single.counts.skipped == 1


async def test_run_single_with_the_offline_providers() -> None:
    out = await evaluation_service.run_single(Settings(), RunRequest.model_validate(item()))
    assert [r.name for r in out.results] == ["faithfulness", "answer_relevancy"]
    assert all(r.status == "ok" for r in out.results)
    assert out.providers.llm == "fake" and out.providers.embedding == "retrivex"
    assert set(out.scores) == {"faithfulness", "answer_relevancy"}
