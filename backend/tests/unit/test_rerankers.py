"""Rerankers: every method on a fixed case, failure typing, bounded concurrency, cascade stages.

No network, no real model: the `fake` LLM, the `retrivex-hash-384` embedder and a stubbed
`CrossEncoder`.
"""

# covers: F-RRK-01, F-RRK-02, F-RRK-03, F-RRK-05, F-RRK-06, F-RRK-07, F-RRK-08, F-RRK-10, F-RRK-11
# covers: F-RRK-12, F-RRK-13

import asyncio
import sys
import threading
import types
import uuid
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np
import pytest

from retrivex.config import Settings
from retrivex.providers.embeddings.base import get_embedder
from retrivex.providers.errors import ProviderError, ProviderUnavailable
from retrivex.providers.llm.base import LLMResult, LLMTask, Message, Usage
from retrivex.providers.llm.fake import FakeLLM
from retrivex.rerank import cross_encoder, registry
from retrivex.rerank.base import (
    RerankerFailed,
    RerankerInvalid,
    RerankerUnavailable,
    RerankResult,
)
from retrivex.rerank.bm25 import BM25Reranker, bm25_scores
from retrivex.rerank.cascade import CascadeReranker, CascadeStage
from retrivex.rerank.llm import (
    LLMListwiseReranker,
    LLMPointwiseReranker,
    parse_grade,
    parse_permutation,
    window_starts,
)
from retrivex.rerank.simple import (
    ContextualReranker,
    DiversityReranker,
    LostInMiddleReranker,
    RRFReranker,
    fuse,
    lost_in_middle_order,
    mmr_select,
    rrf_scores,
)
from retrivex.retrieval.base import RetrievedChunk

QUERY = "boil pasta salted water"
CASE = [
    "Tomato seedlings need sunlight and regular watering in spring.",
    "Telescopes gather light from distant galaxies.",
    "Bring a large pot of salted water to a rolling boil and add the pasta.",
    "Compost improves soil.",
]
BEST = 2  # index of the relevant document in CASE


def chunks(
    texts: Sequence[str], metadata: Sequence[dict[str, Any] | None] | None = None
) -> list[RetrievedChunk]:
    out = []
    for i, text in enumerate(texts):
        meta = metadata[i] if metadata is not None else {}
        out.append(
            RetrievedChunk(
                chunk_id=uuid.UUID(int=i + 1),
                document_id=uuid.UUID(int=1000 + i),
                text=text,
                start_char=0,
                end_char=len(text),
                metadata=meta,  # type: ignore[arg-type]  # null metadata is a tested case
                score=1.0 - i / 100,
                rank=i + 1,
            )
        )
    return out


def order_of(result: RerankResult) -> list[int]:
    return [c.chunk_id.int - 1 for c in result.items]


class StubLLM:
    """Replies with `reply(prompt_user_message, call_number)` or raises what it returns."""

    provider = "stub"
    default_model = "stub-1"

    def __init__(self, reply: Callable[[str, int], str | Exception]) -> None:
        self._reply = reply
        self.calls = 0
        self.in_flight = 0
        self.max_in_flight = 0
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
        self.calls += 1
        number = self.calls
        self.tasks.append(task)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(0)
            outcome = self._reply(messages[-1].content, number)
        finally:
            self.in_flight -= 1
        if isinstance(outcome, Exception):
            raise outcome
        return LLMResult(
            text=outcome,
            provider=self.provider,
            model=model or self.default_model,
            usage=Usage(10, 2),
            cost_usd=None,
            latency_ms=1.0,
        )


def provider_error(reason: str = "upstream_error") -> ProviderError:
    return ProviderError("boom", provider="stub", reason=reason)


def ctx(llm: Any = None) -> registry.BuildContext:
    return registry.BuildContext(settings=Settings(environment="test"), llm=llm or FakeLLM())


# --- RRF (F-RRK-02) ------------------------------------------------------------------------------


async def test_rrf_first_item_scores_one_over_61() -> None:
    result = await RRFReranker().rerank("q", chunks(["a", "b", "c"]), 3)
    assert result.items[0].scores["rerank"] == pytest.approx(1 / 61)
    assert [c.scores["rerank"] for c in result.items] == pytest.approx(rrf_scores(3))
    assert result.score_kind == "rank_fusion"
    assert [c.rank for c in result.items] == [1, 2, 3]


def test_rrf_fuse_sums_a_chunk_that_is_in_two_lists() -> None:
    a, b, c = chunks(["a", "b", "c"])
    fused = fuse([[a, b], [b, c]], top_k=5)
    assert [x.text for x in fused] == ["b", "a", "c"]
    assert fused[0].scores["rerank"] == pytest.approx(1 / 62 + 1 / 61)
    assert len([x for x in fused if x.text == "b"]) == 1


# --- lost in the middle (F-RRK-10) ---------------------------------------------------------------


def test_lost_in_middle_order_example() -> None:
    assert lost_in_middle_order(8) == [0, 2, 4, 6, 7, 5, 3, 1]
    assert lost_in_middle_order(2) == [0, 1]
    assert lost_in_middle_order(1) == [0]
    assert lost_in_middle_order(0) == []


async def test_lost_in_middle_reorders_and_truncates() -> None:
    items = chunks([str(i) for i in range(10)])
    result = await LostInMiddleReranker().rerank("q", items, 8)
    assert order_of(result) == [0, 2, 4, 6, 7, 5, 3, 1]
    assert [c.rank for c in result.items] == list(range(1, 9))
    assert "rerank" not in result.items[0].scores  # adds no score
    two = await LostInMiddleReranker().rerank("q", items[:2], 5)
    assert order_of(two) == [0, 1]


async def test_lost_in_middle_runs_the_pre_reranker_first() -> None:
    result = await LostInMiddleReranker(BM25Reranker()).rerank(QUERY, chunks(CASE), 4)
    # bm25 order: BEST first, then the zero-score documents in input order -> [2, 0, 1, 3];
    # the interleave of four positions is 0, 2, 3, 1
    assert order_of(result) == [2, 1, 3, 0]
    assert result.implementation == "lost_in_middle(bm25)"
    assert result.items[0].scores["rerank"] > 0


# --- BM25 / FlashRank (F-RRK-06) -----------------------------------------------------------------


async def test_bm25_puts_the_relevant_document_first() -> None:
    result = await BM25Reranker().rerank(QUERY, chunks(CASE), 2)
    assert order_of(result)[0] == BEST
    assert len(result.items) == 2
    assert result.score_kind == "lexical"
    assert result.items[0].score > result.items[1].score >= 0


async def test_bm25_duplicate_texts_each_appear_once() -> None:
    items = chunks(["salted water boil", "salted water boil", "gardening"])
    result = await BM25Reranker().rerank(QUERY, items, 5)
    assert sorted(order_of(result)) == [0, 1, 2]
    assert order_of(result)[:2] == [0, 1]  # ties keep input order


def test_bm25_document_frequency_uses_tokens_not_substrings() -> None:
    # "cat" is a substring of "category" but not a token of it: only doc 0 has the term.
    scores = bm25_scores("cat", ["a cat sat", "category theory", "dogs"])
    assert scores[0] > 0 and scores[1] == 0 and scores[2] == 0
    n, df = 3, 1
    import math

    idf = math.log((n - df + 0.5) / (df + 0.5) + 1)
    avgdl = (3 + 2 + 1) / 3
    expected = idf * 1 * 2.5 / (1 + 1.5 * (1 - 0.75 + 0.75 * 3 / avgdl))
    assert scores[0] == pytest.approx(expected)


async def test_flashrank_reports_the_bm25_implementation() -> None:
    result = await registry.build("flashrank", None, {}, ctx()).rerank(QUERY, chunks(CASE), 3)
    assert result.implementation == "bm25"
    assert result.notes and "BM25" in result.notes[0]
    assert order_of(result)[0] == BEST


# --- diversity (F-RRK-11) ------------------------------------------------------------------------


def test_mmr_select_worked_example() -> None:
    relevance = [0.9, 0.85, 0.3]
    similarity = np.array([[1.0, 0.95, 0.1], [0.95, 1.0, 0.1], [0.1, 0.1, 1.0]])
    # lambda 0.7: pick 0; then 1 -> 0.7*0.85 - 0.3*0.95 = 0.31 ; 2 -> 0.7*0.3 - 0.3*0.1 = 0.18
    assert mmr_select(relevance, similarity, 0.7, 3) == [0, 1, 2]
    # lambda 0.3: 1 -> 0.255 - 0.665 = -0.41 ; 2 -> 0.09 - 0.07 = 0.02 -> picks 2 first
    assert mmr_select(relevance, similarity, 0.3, 3) == [0, 2, 1]
    # lambda 0: the first pick is a tie at 0, so the first input document wins
    assert mmr_select(relevance, similarity, 0.0, 1) == [0]


async def test_diversity_selects_by_relevance_then_novelty() -> None:
    embedder = get_embedder("retrivex-hash-384")
    items = chunks(
        [
            "salted water rolling boil pasta",
            "salted water rolling boil pasta",  # exact duplicate of the best
            "pasta sauce with herbs and salt",
            "telescope galaxies distant light",
        ]
    )
    relevance_only = await DiversityReranker(embedder, 1.0).rerank(QUERY, items, 4)
    assert order_of(relevance_only)[:2] == [0, 1]
    diverse = await DiversityReranker(embedder, 0.3).rerank(QUERY, items, 4)
    order = order_of(diverse)
    assert order[0] in (0, 1)
    assert order.index(1 if order[0] == 0 else 0) > 1  # the duplicate is pushed down
    first = diverse.items[0]
    assert first.scores["mmr_rank"] == 1.0
    assert first.scores["rerank"] == pytest.approx(first.score)  # raw relevance
    assert diverse.score_kind == "relevance"
    assert diverse.provider == "retrivex"


def test_diversity_rejects_lambda_outside_zero_one() -> None:
    embedder = get_embedder("retrivex-hash-384")
    for bad in (-0.1, 1.5):
        with pytest.raises(RerankerInvalid):
            DiversityReranker(embedder, bad)
    with pytest.raises(RerankerInvalid):
        registry.build("diversity", None, {"lambda_param": 2}, ctx())


async def test_diversity_embedding_failure_is_typed_not_unscored_order() -> None:
    class Broken:
        model_id = "broken"
        provider = "stub"
        dim = 3
        max_tokens = 1
        batch_size = 1
        price_per_million_tokens = 0.0

        async def embed_documents(self, texts: list[str]) -> list[list[float]]:
            raise provider_error("embed_down")

        async def embed_query(self, text: str) -> list[float]:
            raise provider_error("embed_down")

    with pytest.raises(RerankerFailed) as caught:
        await DiversityReranker(Broken(), 0.7).rerank("q", chunks(["a", "b"]), 2)
    assert caught.value.cause == "embed_down"


# --- contextual (F-RRK-12) -----------------------------------------------------------------------


class Spy:
    name = "spy"

    def __init__(self) -> None:
        self.texts: list[str] = []

    async def rerank(self, query: str, items: Sequence[RetrievedChunk], top_k: int) -> RerankResult:
        self.texts = [i.text for i in items]
        return RerankResult(
            items=[i.with_(rank=n) for n, i in enumerate(reversed(items), 1)][:top_k],
            implementation="spy",
            score_kind="none",
        )


async def test_contextual_prefixes_for_the_base_and_restores_the_text() -> None:
    spy = Spy()
    meta = [
        {"source": "a.pdf", "title": "Cooking", "heading_path": ["Pasta", "Boiling"]},
        None,  # null metadata must not fail
        {"page": 3, "author": ""},
    ]
    items = chunks(["x", "y", "z"], meta)
    result = await ContextualReranker(spy).rerank("q", items, 3)
    assert spy.texts[0] == "[source: a.pdf | title: Cooking | section: Pasta > Boiling]\nx"
    assert spy.texts[1] == "y"
    assert spy.texts[2] == "[page: 3]\nz"
    assert [c.text for c in result.items] == ["z", "y", "x"]  # originals restored
    assert result.implementation == "contextual(spy)"


# --- cross-encoder / BGE (F-RRK-03, F-RRK-05) ----------------------------------------------------


def install_fake_cross_encoder(
    monkeypatch: pytest.MonkeyPatch, *, fail: bool = False
) -> dict[str, Any]:
    seen: dict[str, Any] = {"loads": [], "threads": []}

    class FakeCrossEncoder:
        def __init__(self, name: str) -> None:
            seen["loads"].append(name)

        def predict(self, pairs: list[tuple[str, str]], **kwargs: Any) -> list[float]:
            seen["threads"].append(threading.get_ident())
            if fail:
                raise RuntimeError("model blew up")
            return [float(len(set(q.split()) & set(t.lower().split()))) for q, t in pairs]

    module = types.ModuleType("sentence_transformers")
    module.CrossEncoder = FakeCrossEncoder  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sentence_transformers", module)
    monkeypatch.setattr(cross_encoder, "sentence_transformers_installed", lambda: True)
    monkeypatch.setattr(registry, "sentence_transformers_installed", lambda: True)
    monkeypatch.setattr(cross_encoder, "_MODELS", {})
    return seen


async def test_cross_encoder_sorts_by_model_score_off_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = install_fake_cross_encoder(monkeypatch)
    texts = [f"filler {i}" for i in range(10)]
    texts[7] = "boil pasta salted water"
    result = await registry.build("cross_encoder", None, {}, ctx()).rerank(QUERY, chunks(texts), 5)
    assert len(result.items) == 5
    assert order_of(result)[0] == 7
    scores = [c.scores["rerank"] for c in result.items]
    assert scores == sorted(scores, reverse=True)
    assert result.implementation == f"cross_encoder:{cross_encoder.DEFAULT_MODEL}"
    assert result.provider == "local" and result.score_kind == "model"
    assert seen["loads"] == [cross_encoder.DEFAULT_MODEL]
    assert seen["threads"] and seen["threads"][0] != threading.get_ident()


async def test_bge_uses_the_bge_model(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = install_fake_cross_encoder(monkeypatch)
    result = await registry.build("bge", None, {}, ctx()).rerank(QUERY, chunks(CASE), 2)
    assert seen["loads"] == ["BAAI/bge-reranker-base"]
    assert result.model == "BAAI/bge-reranker-base"
    other = await registry.build("cross-encoder", "BAAI/bge-reranker-base", {}, ctx()).rerank(
        QUERY, chunks(CASE), 2
    )
    assert other.implementation == "cross_encoder:BAAI/bge-reranker-base"


async def test_cross_encoder_scoring_failure_is_typed(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_cross_encoder(monkeypatch, fail=True)
    with pytest.raises(RerankerFailed) as caught:
        await registry.build("cross_encoder", None, {}, ctx()).rerank(QUERY, chunks(CASE), 3)
    assert caught.value.cause == "model_load_or_predict_failed"


def test_cross_encoder_without_the_extra_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cross_encoder, "sentence_transformers_installed", lambda: False)
    monkeypatch.setattr(registry, "sentence_transformers_installed", lambda: False)
    for method in ("cross_encoder", "bge"):
        with pytest.raises(RerankerUnavailable) as caught:
            registry.build(method, None, {}, ctx())
        assert caught.value.reason == "reranker_unavailable"
        assert caught.value.cause == "not_installed"
    statuses = {m["name"]: m["status"] for m in registry.list_methods()}
    assert statuses["cross_encoder"] == statuses["bge"] == "unavailable"


@pytest.mark.local_models
async def test_real_cross_encoder_ranks_the_relevant_document_first() -> None:
    result = await registry.build("cross_encoder", None, {}, ctx()).rerank(QUERY, chunks(CASE), 4)
    assert order_of(result)[0] == BEST


# --- LLM pointwise (F-RRK-07) --------------------------------------------------------------------


def test_parse_grade() -> None:
    assert parse_grade("7") == 7.0
    assert parse_grade("Score: 7.5/10") == 7.5
    assert parse_grade("11") == 10.0
    assert parse_grade("-3") == 0.0
    assert parse_grade("0-10") is None  # echoing the scale is not a grade
    assert parse_grade("no idea") is None


async def test_pointwise_with_the_fake_llm_orders_by_overlap() -> None:
    result = await LLMPointwiseReranker(FakeLLM()).rerank(QUERY, chunks(CASE), 3)
    assert order_of(result)[0] == BEST
    assert result.items[0].scores["rerank"] == 10.0
    assert result.provider == "fake"
    assert result.status == "ok" and result.usage.calls == 4


async def test_pointwise_clamps_replies() -> None:
    llm = StubLLM(lambda prompt, n: "11" if n == 1 else "7")
    result = await LLMPointwiseReranker(llm).rerank("q", chunks(["a", "b"]), 2)
    assert sorted(c.scores["rerank"] for c in result.items) == [7.0, 10.0]


async def test_pointwise_failed_document_is_unscored_not_zero() -> None:
    def reply(prompt: str, n: int) -> str | Exception:
        doc = prompt.partition("Document:\n")[2]
        return provider_error("boom") if "salted" in doc else "4"

    result = await LLMPointwiseReranker(StubLLM(reply)).rerank(QUERY, chunks(CASE), 4)
    assert result.status == "partial"
    assert result.error and "1 of 4" in result.error
    failed = chunks(CASE)[BEST].chunk_id
    assert result.unscored_ids == {failed}
    last = result.items[-1]
    assert last.chunk_id == failed and "rerank" not in last.scores  # not 0.0
    assert all(c.scores["rerank"] == 4.0 for c in result.items[:-1])


async def test_pointwise_all_failures_raise() -> None:
    llm = StubLLM(lambda p, n: provider_error("overloaded"))
    with pytest.raises(RerankerFailed) as caught:
        await LLMPointwiseReranker(llm).rerank("q", chunks(["a", "b"]), 2)
    assert "overloaded" in caught.value.cause


async def test_pointwise_unconfigured_llm_is_not_swallowed() -> None:
    llm = StubLLM(
        lambda p, n: ProviderUnavailable("no key", reason="not_configured")  # type: ignore[arg-type]
    )
    with pytest.raises(ProviderUnavailable):
        await LLMPointwiseReranker(llm).rerank("q", chunks(["a"]), 1)


async def test_pointwise_concurrency_is_bounded() -> None:
    llm = StubLLM(lambda p, n: "5")
    result = await LLMPointwiseReranker(llm).rerank("q", chunks([f"d{i}" for i in range(20)]), 20)
    assert llm.calls == 20 and len(result.items) == 20
    assert 1 < llm.max_in_flight <= 5


# --- LLM listwise (F-RRK-08) ---------------------------------------------------------------------


def test_window_starts_from_the_end() -> None:
    assert window_starts(10, 10, 5) == [0]
    assert window_starts(3, 10, 5) == [0]
    assert window_starts(25, 10, 5) == [15, 10, 5, 0]
    assert window_starts(12, 10, 5) == [2, 0]


def test_parse_permutation() -> None:
    assert parse_permutation("[3, 1, 2]", 3) == [2, 0, 1]
    assert parse_permutation("```json\n[2]\n```", 3) == [1, 0, 2]  # missing ones keep their order
    assert parse_permutation("Order: 2 > 1", 2) == [1, 0]
    assert parse_permutation("[9, 9, 2, 2]", 3) == [1, 0, 2]  # out of range and repeats dropped
    assert parse_permutation("nothing useful", 3) is None


async def test_listwise_makes_one_call_for_ten_or_fewer() -> None:
    llm = StubLLM(lambda p, n: "[4, 3, 2, 1]")
    result = await LLMListwiseReranker(llm).rerank("q", chunks(["a", "b", "c", "d"]), 4)
    assert llm.calls == 1
    assert order_of(result) == [3, 2, 1, 0]
    assert result.score_kind == "positional"
    assert [c.scores["rerank"] for c in result.items] == pytest.approx([1, 1 / 2, 1 / 3, 1 / 4])


async def test_listwise_windows_move_from_the_end_in_steps_of_five() -> None:
    seen: list[list[str]] = []

    def reply(prompt: str, n: int) -> str:
        passages = [ln.split("] ", 1)[1] for ln in prompt.splitlines() if ln.startswith("[")]
        seen.append(passages)
        return str(list(range(len(passages), 0, -1)))  # reverse the window

    llm = StubLLM(reply)
    items = chunks([f"p{i:02d}" for i in range(25)])
    result = await LLMListwiseReranker(llm).rerank("q", items, 25)
    assert llm.calls == 4
    assert seen[0] == [f"p{i:02d}" for i in range(15, 25)]  # last ten first
    assert len(seen[1]) == len(seen[2]) == len(seen[3]) == 10
    assert sorted(order_of(result)) == list(range(25))
    assert result.status == "ok" and not result.unscored_ids


async def test_listwise_unparseable_reply_keeps_the_window_order() -> None:
    llm = StubLLM(lambda p, n: "I cannot decide")
    items = chunks(["a", "b", "c"])
    with pytest.raises(RerankerFailed):  # no window could be ranked at all
        await LLMListwiseReranker(llm).rerank("q", items, 3)


async def test_listwise_failed_window_is_partial_and_uncovered_items_are_unscored() -> None:
    # 12 documents: windows start at 2 then 0. The first window (2..11) fails; the second (0..9)
    # works, so documents 10 and 11 were never ranked.
    llm = StubLLM(lambda p, n: provider_error() if n == 1 else "[2, 1]")
    items = chunks([f"p{i}" for i in range(12)])
    result = await LLMListwiseReranker(llm).rerank("q", items, 12)
    assert result.status == "partial" and result.error
    assert result.unscored_ids == {items[i].chunk_id for i in (10, 11)}
    scored = [c for c in result.items if "rerank" in c.scores]
    assert len(scored) == 10  # only documents a successful window covered carry a score


async def test_listwise_with_the_fake_llm() -> None:
    result = await LLMListwiseReranker(FakeLLM()).rerank(QUERY, chunks(CASE), 4)
    assert order_of(result)[0] == BEST and result.provider == "fake"


# --- cascade (F-RRK-13) --------------------------------------------------------------------------


async def test_default_cascade_keeps_20_then_5_of_30() -> None:
    texts = [f"filler {i} notes" for i in range(29)] + ["boil pasta salted water"]
    result = await registry.build("cascade", None, {}, ctx()).rerank(QUERY, chunks(texts), 10)
    assert [(s.method, s.input_count, s.output_count) for s in result.stages] == [
        ("bm25", 30, 20),
        ("llm_pointwise", 20, 5),
    ]
    assert len(result.items) == 5 and order_of(result)[0] == 29
    assert result.status == "ok"
    assert result.implementation == "cascade(bm25 > llm_pointwise)"
    assert result.provider == "fake" and result.usage.calls == 20


async def test_cascade_records_a_failing_stage_as_skipped() -> None:
    llm = StubLLM(lambda p, n: provider_error("down"))
    stages = [
        CascadeStage("bm25", 3, BM25Reranker()),
        CascadeStage("llm_pointwise", 2, LLMPointwiseReranker(llm)),
    ]
    result = await CascadeReranker(stages).rerank(QUERY, chunks(CASE), 5)
    assert result.status == "partial"
    assert [s.status for s in result.stages] == ["ok", "skipped"]
    assert result.stages[1].error and "reranker_failed" in result.stages[1].error
    assert len(result.items) == 2  # truncated to keep, scores are the bm25 ones
    assert all(c.scores["rerank"] >= 0 for c in result.items)
    assert result.score_kind == "lexical"


async def test_cascade_with_an_unbuildable_stage_and_no_working_stage_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cross_encoder, "sentence_transformers_installed", lambda: False)
    monkeypatch.setattr(registry, "sentence_transformers_installed", lambda: False)
    only = registry.build("cascade", None, {"stages": [{"method": "bge", "keep": 3}]}, ctx())
    with pytest.raises(RerankerFailed) as caught:
        await only.rerank(QUERY, chunks(CASE), 3)
    assert caught.value.cause == "all_stages_skipped"
    mixed = registry.build(
        "cascade",
        None,
        {"stages": [{"method": "bm25", "keep": 3}, {"method": "bge", "keep": 2}]},
        ctx(),
    )
    result = await mixed.rerank(QUERY, chunks(CASE), 3)
    assert result.status == "partial" and result.stages[1].status == "skipped"
    assert "not_installed" in (result.stages[1].error or "") or "extra" in (
        result.stages[1].error or ""
    )


def test_cascade_cannot_nest_and_validates_stages() -> None:
    with pytest.raises(RerankerInvalid):
        registry.build("cascade", None, {"stages": [{"method": "cascade", "keep": 3}]}, ctx())
    with pytest.raises(RerankerInvalid):
        registry.build("cascade", None, {"stages": [{"method": "nope", "keep": 3}]}, ctx())
    with pytest.raises(RerankerInvalid):
        registry.build("cascade", None, {"stages": []}, ctx())


# --- registry (F-RRK-01) -------------------------------------------------------------------------


def test_unknown_method_and_forbidden_parameter_keys_are_400_errors() -> None:
    with pytest.raises(RerankerInvalid) as caught:
        registry.build("magic", None, {}, ctx())
    assert caught.value.reason == "unknown_method" and caught.value.status_code == 400
    for key in ("provider", "model"):
        with pytest.raises(RerankerInvalid) as bad:
            registry.build("bm25", None, {key: "x"}, ctx())
        assert bad.value.reason == "invalid_parameters" and bad.value.details["key"] == key
    with pytest.raises(RerankerInvalid):
        registry.build("rrf", None, {"nonsense": 1}, ctx())
    with pytest.raises(RerankerInvalid):
        registry.build("bm25", "some-model", {}, ctx())


@pytest.mark.parametrize(
    ("alias", "canonical"),
    [
        ("cross-encoder", "cross_encoder"),
        ("llm", "llm_pointwise"),
        ("listwise-llm", "llm_listwise"),
        ("lost-in-middle", "lost_in_middle"),
        ("BM25", "bm25"),
    ],
)
def test_aliases(alias: str, canonical: str) -> None:
    assert registry.get_info(alias).name == canonical


def test_deferred_methods_are_listed_and_refused() -> None:
    methods = {m["name"]: m for m in registry.list_methods()}
    assert methods["cohere"]["status"] == methods["llm_pairwise"]["status"] == "deferred"
    for name in ("cohere", "llm_pairwise", "pairwise-llm"):
        with pytest.raises(RerankerUnavailable) as caught:
            registry.build(name, None, {}, ctx())
        assert caught.value.cause == "deferred"
    assert methods["bm25"]["available"] and methods["bm25"]["parameters"]["k1"]["default"] == 1.5
    assert registry.DEFAULT_METHOD == "bm25"
    assert set(registry.available_names()) >= {
        "bm25", "flashrank", "rrf", "llm_pointwise", "llm_listwise", "lost_in_middle",
        "diversity", "contextual", "cascade",
    }  # fmt: skip


@pytest.mark.parametrize(
    "method",
    ["bm25", "flashrank", "contextual", "llm_pointwise", "llm_listwise", "cascade"],
)
async def test_every_available_method_reorders_the_fixed_case(method: str) -> None:
    # The input order puts the relevant document third; each method must bring it to the top.
    result = await registry.build(method, None, {}, ctx()).rerank(QUERY, chunks(CASE), 4)
    assert order_of(result)[0] == BEST, method
    assert [c.rank for c in result.items] == list(range(1, len(result.items) + 1))
    assert all(c.stage == "rerank" for c in result.items)


async def test_diversity_rrf_and_lost_in_middle_on_the_fixed_case() -> None:
    div = await registry.build("diversity", None, {"lambda_param": 1.0}, ctx()).rerank(
        QUERY, chunks(CASE), 4
    )
    assert order_of(div)[0] == BEST
    rrf = await registry.build("rrf", None, {"k": 10}, ctx()).rerank(QUERY, chunks(CASE), 4)
    assert order_of(rrf) == [0, 1, 2, 3]
    assert rrf.items[0].scores["rerank"] == pytest.approx(1 / 11)
    lim = await registry.build("lost_in_middle", None, {"pre_reranker": "bm25"}, ctx()).rerank(
        QUERY, chunks(CASE), 4
    )
    assert order_of(lim)[0] == BEST  # the strongest stays at the start
    assert lim.implementation == "lost_in_middle(bm25)"


async def test_results_keep_the_input_score_and_rewrite_rank() -> None:
    result = await BM25Reranker().rerank(QUERY, chunks(CASE), 4)
    best = result.items[0]
    assert best.scores["input"] == pytest.approx(1.0 - BEST / 100)
    assert best.rank == 1 and best.score == best.scores["rerank"]


# --- review B1 / A5 leftovers -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "texts"),
    [
        ("机器学习", ["天气很好。", "机器学习是人工智能的一个分支。"]),
        ("кошка", ["Собака лает.", "Маленькая кошка спит."]),
        ("café", ["The cafeteria closed.", "The café opens at nine."]),
    ],
)
async def test_bm25_ranks_text_of_any_script(query: str, texts: list[str]) -> None:
    result = await BM25Reranker().rerank(query, chunks(texts), 2)
    assert result.status == "ok"
    assert order_of(result) == [1, 0]
    assert result.items[0].score > 0.0


async def test_bm25_without_a_query_term_says_degraded_and_scores_nothing() -> None:
    result = await BM25Reranker().rerank("?! 🙂", chunks(["a cat", "a dog"]), 2)
    assert result.status == "degraded" and result.error
    assert order_of(result) == [0, 1]
    assert result.unscored_ids == {c.chunk_id for c in result.items}
    assert all("rerank" not in c.scores for c in result.items)


async def test_cascade_reports_a_degraded_stage() -> None:
    cascade = CascadeReranker([CascadeStage("bm25", 2, BM25Reranker())])
    result = await cascade.rerank("???", chunks(["a", "b", "c"]), 2)
    assert result.status == "partial"
    assert [s.status for s in result.stages] == ["degraded"]
    assert order_of(result) == [0, 1]


@pytest.mark.parametrize(
    ("reply", "size", "order"),
    [
        (
            "The ranking is 3 > 1 > 2. Passages 4, 5, 6, 7 are irrelevant.",
            7,
            [3, 1, 2, 4, 5, 6, 7],
        ),
        ("3 > 1 = 2 > 4", 4, [3, 1, 2, 4]),
        (
            "Ranking: 5 > 2 > 8. Not relevant: 1, 3, 4, 6, 7, 9, 10",
            10,
            [5, 2, 8, 1, 3, 4, 6, 7, 9, 10],
        ),
    ],
)
def test_parse_permutation_prefers_a_ranking_chain_over_a_list(
    reply: str, size: int, order: list[int]
) -> None:
    assert parse_permutation(reply, size) == [n - 1 for n in order]
