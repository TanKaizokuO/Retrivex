"""Review A4: verdicts, claims, relevancy and the scoring depth.

covers: F-EVL-01, F-EVL-02, F-EVL-03, F-EVL-04, F-EVL-09
"""

from typing import Any

import pytest

import retrieval_contract as contract
from retrivex.bench.golden import GoldenItem, Span
from retrivex.evaluation import metrics, runner
from retrivex.providers.llm.base import LLMResult, LLMTask, Message, Usage
from retrivex.providers.llm.fake import FakeLLM
from retrivex.retrieval.base import RetrievedChunk
from retrivex.retrieval.memory_backend import MemorySearchBackend
from retrivex.retrieval.registry import get_strategy

CONTEXT = [
    "Bring a large pot of salted water to a rolling boil. Add the pasta and boil it.",
    "Telescopes gather light from distant galaxies.",
]


class Judge:
    """Claims are `claims`, every verdict is `verdict`."""

    provider = "scripted"
    default_model = "scripted-1"

    def __init__(self, verdict: str = "yes", claims: str = '["a claim"]') -> None:
        self.verdict, self.claims = verdict, claims

    async def complete(
        self, messages: list[Message], *, task: LLMTask = LLMTask.GENERIC, **kwargs: Any
    ) -> LLMResult:
        text = self.claims if task is LLMTask.EXTRACT_CLAIMS else self.verdict
        return LLMResult(text, self.provider, self.default_model, Usage(1, 1), 0.0, 1.0)


# -- A4-2 -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "reply",
    [
        "<think>\nOkay, the",
        "Based on the context, yes",
        "Maybe.",
        "Yes and no.",
        "yes/no",
        "Nothing says so",
        "Partially supported",
    ],
)
async def test_a_reply_that_is_neither_yes_nor_no_is_not_scored_zero(reply: str) -> None:
    result = await metrics.faithfulness(Judge(reply), "Boil the water.", CONTEXT)
    assert (result.status, result.value) == ("error", None), result
    assert result.details["unknown_verdicts"] == 1


@pytest.mark.parametrize(
    ("reply", "score"),
    [
        ("Answer: yes", 1.0),
        ("**Answer:** Yes.", 1.0),
        ("Supported.", 1.0),
        ("<think>\nThe passage says no such thing? It does.\n</think>\n\nyes", 1.0),
        ("The answer is yes", 1.0),
        ("Not supported.", 0.0),
        ("Supported: no", 0.0),
        ("<think>yes?</think> No", 0.0),
        ("Unsupported", 0.0),
    ],
)
async def test_clear_verdicts_are_read(reply: str, score: float) -> None:
    result = await metrics.faithfulness(Judge(reply), "Boil the water.", CONTEXT)
    assert (result.status, result.value) == ("ok", score), result


async def test_a_think_block_before_the_claims_does_not_force_the_fallback() -> None:
    llm = Judge(claims='<think>\nTwo facts.\n</think>\n["one", "two"]')
    result = await metrics.faithfulness(llm, "Boil the water.", CONTEXT)
    assert result.details["claim_source"] == "llm" and result.details["claims"] == 2


# -- A4-6 -----------------------------------------------------------------------------------------


async def test_a_reply_of_no_claims_is_skipped_not_scored_zero() -> None:
    llm = Judge("no", claims="[]")
    for result in (
        await metrics.faithfulness(llm, "I cannot answer that from the context.", CONTEXT),
        await metrics.context_recall(llm, "Nothing to claim.", CONTEXT),
    ):
        assert (result.status, result.value) == ("skipped", None), result
        assert result.reason == "the text holds no claims" and result.details["llm_calls"] == 1


# -- A4-8 -----------------------------------------------------------------------------------------


async def test_a_citation_marker_is_not_a_claim() -> None:
    answer = (
        "Bring a large pot of salted water to a rolling boil. [1] "
        "Telescopes gather light from distant galaxies. [2]"
    )
    result = await metrics.faithfulness(FakeLLM(), answer, CONTEXT)
    assert (result.value, result.details["claims"]) == (1.0, 2), result


def test_only_markers_naming_a_passage_are_removed() -> None:
    text = "Read argv[0] first [1]. Then [2, 3] and [7]."
    assert metrics.strip_citations(text, 3) == "Read argv[0] first. Then and [7]."


# -- A4-10 ----------------------------------------------------------------------------------------


class Vectors:
    provider = "fixed"
    model_id = "fixed-2"
    price_per_million_tokens = 0.0

    def __init__(self, query: list[float], doc: list[float]) -> None:
        self.query, self.doc = query, doc

    async def embed_query(self, text: str) -> list[float]:
        return self.query

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.doc]


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
async def test_a_non_finite_embedding_is_not_a_perfect_relevancy(bad: float) -> None:
    result = await metrics.answer_relevancy(Vectors([1.0, 0.0], [bad, 1.0]), "q", "a")  # type: ignore[arg-type]
    assert (result.status, result.value) == ("error", None), result


async def test_relevancy_reports_what_the_embedding_cost() -> None:
    embedder = Vectors([1.0, 0.0], [1.0, 0.0])
    embedder.price_per_million_tokens = 2.0
    result = await metrics.answer_relevancy(embedder, "q" * 40, "a" * 80)  # type: ignore[arg-type]
    assert result.details["cost_usd"] == pytest.approx(30 * 2.0 / 1e6)


# -- A4-7 -----------------------------------------------------------------------------------------

DOC = contract.PROJECT_A
QUOTE = "The server listens on port 7420 by default"


def _chunk(n: int) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=contract.uuid.UUID(int=100 + n),
        document_id=DOC,
        text="",
        start_char=100 * n,
        end_char=100 * n + 100,
        metadata={},
        score=1.0,
    )


def _item(*positions: int) -> GoldenItem:
    return GoldenItem(
        id="q",
        group="g",
        question="Which port?",
        evidence=[QUOTE],
        doc="a.md",
        spans=[Span(doc="a.md", start=100 * n, end=100 * n + 100) for n in positions],
    )


def test_a_metric_deeper_than_the_ranking_is_omitted() -> None:
    ranking = [_chunk(n) for n in range(5)]
    score = runner.score_retrieval(_item(0), ranking, {DOC: "a.md"}, 1, returned=5, depth=5)
    assert set(score.scores) == {"hit@1", "hit@3", "hit@5", "recall@5", "context_precision"}
    three = runner.score_retrieval(_item(0), ranking[:3], {DOC: "a.md"}, 1, returned=3, depth=3)
    assert set(three.scores) == {"hit@1", "hit@3", "context_precision"}


def test_deeper_results_count_for_at_k_but_not_for_what_was_returned() -> None:
    ranking = [_chunk(n) for n in range(10)]  # only the eighth is relevant
    score = runner.score_retrieval(_item(7), ranking, {DOC: "a.md"}, 1, returned=5, depth=10)
    assert (score.scores["hit@5"], score.scores["hit@10"]) == (0.0, 1.0)
    assert score.scores["mrr@10"] == 0.125
    assert score.relevant_ranks == [] and score.scores["context_precision"] == 0.0


CONFIGS: list[dict[str, Any]] = [
    {"method": "semantic"},
    {"method": "keyword"},
    {"method": "hybrid"},
    {"method": "metadata_filter"},
    {"method": "mmr"},
    {"method": "ensemble"},
    {"method": "hyde"},
    {"method": "query_expansion"},
]


@pytest.mark.parametrize("config", CONFIGS, ids=lambda c: c["method"])
async def test_ranking_deeper_keeps_the_start_where_it_says_so(config: dict[str, Any]) -> None:
    method = config["method"]
    augmentation = {"hyde": "hyde", "query_expansion": "expansion"}.get(method)
    base = "hybrid" if augmentation else method
    assert runner.ranking_extends(base, augmentation, 20)
    corpus = contract.build_corpus()
    backend = MemorySearchBackend(
        corpus.chunks, contract.PROJECT_A, documents=corpus.document_texts()
    )
    strategy = get_strategy(method)
    deep = await strategy(backend, contract.request(top_k=runner.SCORE_DEPTH))
    for top_k in (1, 3, 5):
        shallow = await strategy(backend, contract.request(top_k=top_k))
        ids = [c.chunk_id for c in shallow.chunks]
        assert ids == [c.chunk_id for c in deep.chunks][: len(ids)], (method, top_k)


@pytest.mark.parametrize("parent_size", [1, 300, 100_000])
async def test_a_deeper_parent_ranking_says_where_the_configured_one_ends(parent_size: int) -> None:
    assert runner.ranking_extends("parent_document", None, 20)
    corpus = contract.build_corpus()
    backend = MemorySearchBackend(
        corpus.chunks, contract.PROJECT_A, documents=corpus.document_texts()
    )
    strategy = get_strategy("parent_document")
    deep = await strategy(
        backend, contract.request(top_k=runner.SCORE_DEPTH, parent_size=parent_size)
    )
    for top_k in (1, 2, 3, 5):
        shallow = await strategy(backend, contract.request(top_k=top_k, parent_size=parent_size))
        count = runner.returned_count("parent_document", deep.chunks, top_k)
        expected = [(c.chunk_id, c.start_char, c.end_char) for c in shallow.chunks]
        assert expected == [(c.chunk_id, c.start_char, c.end_char) for c in deep.chunks[:count]]


def test_strategies_whose_order_depends_on_the_depth_are_not_extended() -> None:
    assert not runner.ranking_extends("sentence_window", None, 20)
    assert not runner.ranking_extends("hybrid", "multi_query", 20)
    assert not runner.ranking_extends("mmr", None, 19)
    assert not runner.ranking_extends("ensemble", None, 9)
