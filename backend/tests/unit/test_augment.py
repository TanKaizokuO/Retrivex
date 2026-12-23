"""Query augmentation, the TTL cache, tracing and the query-service helpers.

covers: F-QRY-05, F-QRY-06, F-QRY-07, F-QRY-02, F-RET-06, F-RET-11, X-TRC-01
"""

import json
import uuid
from typing import Any

import pytest
import respx

import retrieval_contract as contract
from retrivex.providers.llm.base import LLMTask
from retrivex.providers.llm.fake import FakeLLM
from retrivex.providers.llm.openai_compat import OpenAICompatLLM
from retrivex.retrieval.augment import (
    Augmenter,
    CachedReply,
    TTLCache,
    cache_key,
    parse_variants,
)
from retrivex.retrieval.base import RetrievalError, RetrievalRequest
from retrivex.retrieval.ensemble import rrf_fuse
from retrivex.retrieval.memory_backend import MemorySearchBackend
from retrivex.retrieval.registry import get_strategy
from retrivex.retrieval.trace import Trace
from retrivex.services.query_service import comparison_hint, plan_method, score_stats

CHAT_URL = "https://llm.example.test/v1/chat/completions"


def chat_reply(content: str) -> dict[str, Any]:
    return {
        "model": "gpt-4o-mini",
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20},
    }


def real_llm() -> OpenAICompatLLM:
    return OpenAICompatLLM(
        base_url="https://llm.example.test/v1", api_key="k", default_model="gpt-4o-mini", retries=0
    )


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


# --- variant parsing (F-QRY-05) ------------------------------------------------------------------


def test_variants_drop_short_items_dedupe_and_keep_the_original_first() -> None:
    # covers: F-QRY-05
    reply = json.dumps(["how to boil pasta", "abc", "How to boil pasta", "pasta cooking time", ""])
    assert parse_variants(reply, "boil pasta", 5) == [
        "boil pasta",
        "how to boil pasta",
        "pasta cooking time",
    ]
    assert len(parse_variants(reply, "boil pasta", 2)) == 2  # the original counts toward n
    assert parse_variants(reply, "boil pasta", 1) == ["boil pasta"]


def test_variants_read_fenced_json_lines_and_objects() -> None:
    fenced = '```json\n["alpha beta", "gamma delta"]\n```'
    assert parse_variants(fenced, "q query", 3) == ["q query", "alpha beta", "gamma delta"]
    lines = "1. alpha beta\n- gamma delta\n* eps zeta\nab"
    assert parse_variants(lines, "q query", 5) == [
        "q query",
        "alpha beta",
        "gamma delta",
        "eps zeta",
    ]
    obj = json.dumps({"queries": ["alpha beta"]})
    assert parse_variants(obj, "q query", 3) == ["q query", "alpha beta"]


# --- the TTL cache -------------------------------------------------------------------------------


def test_cache_expires_evicts_and_keys_on_model_and_params() -> None:
    # covers: F-QRY-05
    clock = Clock()
    cache = TTLCache(max_entries=2, ttl=10.0, clock=clock)
    reply = CachedReply("x", "fake", "fake", 1, 1)
    a = cache_key(LLMTask.MULTI_QUERY, "fake", "m1", "n=3", "q")
    cache.put(a, reply)
    assert cache.get(a) == reply
    clock.now = 10.0
    assert cache.get(a) is None  # expired
    assert a != cache_key(LLMTask.MULTI_QUERY, "fake", "m2", "n=3", "q")  # model is in the key
    assert a != cache_key(LLMTask.MULTI_QUERY, "fake", "m1", "n=4", "q")  # so are the params
    assert a != cache_key(LLMTask.HYDE, "fake", "m1", "n=3", "q")  # and the task
    for i in range(3):
        cache.put(cache_key(LLMTask.HYDE, "fake", "m", "", str(i)), reply)
    assert len(cache) == 2  # the oldest was evicted


async def test_a_cache_hit_makes_no_call_and_a_new_model_misses() -> None:
    cache = TTLCache()
    with respx.mock:
        route = respx.post(CHAT_URL).respond(
            json=chat_reply('["tell me about pasta", "pasta cooking"]')
        )
        augmenter = Augmenter(real_llm(), cache=cache)
        first = await augmenter.generate("multi_query", "boil pasta", 3)
        second = await augmenter.generate("multi_query", "boil pasta", 3)
        assert route.call_count == 1
        assert first.status == second.status == "ok" and not first.cached and second.cached
        assert second.calls == 0 and second.cost_usd == 0.0 and second.prompt_tokens == 0
        assert (
            first.queries
            == second.queries
            == (
                "boil pasta",
                "tell me about pasta",
                "pasta cooking",
            )
        )
        await augmenter.generate("multi_query", "boil pasta", 4)  # other variant count: miss
        await Augmenter(real_llm(), model="gpt-4o", cache=cache).generate(
            "multi_query", "boil pasta", 3
        )  # other model: miss
        assert route.call_count == 3


# --- failure is reported, never replaced by the prompt (F-QRY-05/06/07, spec 4228) ----------------


@pytest.mark.parametrize("kind", ["multi_query", "hyde", "expansion"])
async def test_an_llm_failure_is_reported_and_keeps_the_original_query(kind: str) -> None:
    # covers: F-QRY-05, F-QRY-06, F-QRY-07
    with respx.mock:
        respx.post(CHAT_URL).respond(500, json={"error": {"message": "boom"}})
        result = await Augmenter(real_llm(), cache=TTLCache()).generate(
            kind,
            "how long to boil pasta",  # type: ignore[arg-type]
        )
    assert result.status == "failed" and result.error and "HTTP 500" in result.error
    assert "boom" not in result.error  # the provider's own text is never shown
    assert result.queries == ("how long to boil pasta",)  # never the prompt text
    assert result.source == "llm" and result.provider == "openai_compat" and result.calls == 1


async def test_an_unusable_reply_is_a_failure_not_a_silent_no_op() -> None:
    cache = TTLCache()
    with respx.mock:
        respx.post(CHAT_URL).respond(json=chat_reply('["ab", "cd"]'))  # all too short
        result = await Augmenter(real_llm(), cache=cache).generate("multi_query", "boil pasta", 3)
    assert result.status == "failed" and "no usable" in (result.error or "")
    assert len(cache) == 0  # failures are not cached


async def test_hyde_and_expansion_metadata() -> None:
    # covers: F-QRY-06, F-QRY-07
    long_text = "Boiling pasta takes about ten minutes in salted water. " * 8
    with respx.mock:
        respx.post(CHAT_URL).respond(json=chat_reply(long_text))
        hyde = await Augmenter(real_llm(), cache=TTLCache()).generate("hyde", "boil pasta")
    assert hyde.status == "ok" and len(hyde.metadata["hyde_document"]) == 200
    assert hyde.metadata["original_query"] == "boil pasta"
    assert hyde.queries == (" ".join(long_text.split()),)
    with respx.mock:
        respx.post(CHAT_URL).respond(json=chat_reply("boil pasta simmer heat water"))
        expanded = await Augmenter(real_llm(), cache=TTLCache()).generate("expansion", "boil pasta")
    assert expanded.metadata["expanded_query"] == "boil pasta simmer heat water"
    with respx.mock:  # an expansion that lost the original query gets it back in front
        respx.post(CHAT_URL).respond(json=chat_reply("simmer heat"))
        again = await Augmenter(real_llm(), cache=TTLCache()).generate("expansion", "boil pasta")
    assert again.queries == ("boil pasta simmer heat",)


async def test_one_variant_or_a_blank_query_needs_no_llm_call() -> None:
    llm = real_llm()
    with respx.mock:
        route = respx.post(CHAT_URL).respond(json=chat_reply("[]"))
        one = await Augmenter(llm, cache=TTLCache()).generate("multi_query", "boil pasta", 1)
        blank = await Augmenter(llm, cache=TTLCache()).generate("hyde", "   ")
        assert route.call_count == 0
    assert one.status == "ok" and one.queries == ("boil pasta",) and one.calls == 0
    assert blank.status == "ok" and blank.queries == ("   ",)


# --- the fake LLM handlers -----------------------------------------------------------------------


async def test_fake_handlers_are_rule_based_and_deterministic() -> None:
    from retrivex.providers.llm.prompts import (
        build_expansion_messages,
        build_hyde_messages,
        build_multi_query_messages,
    )

    llm = FakeLLM()
    query = "What is the cost of a fast start?"
    multi = await llm.complete(build_multi_query_messages(query, 2), task=LLMTask.MULTI_QUERY)
    variants = json.loads(multi.text)
    assert len(variants) == 2 and variants[0] == "cost fast start"
    assert multi.provider == "fake"
    hyde = await llm.complete(build_hyde_messages(query), task=LLMTask.HYDE)
    assert hyde.text.startswith("Cost fast start.") and "cost fast start" in hyde.text
    exp = await llm.complete(build_expansion_messages(query), task=LLMTask.QUERY_EXPANSION)
    assert exp.text.startswith(query) and "price" in exp.text and "quick" in exp.text
    again = await llm.complete(build_multi_query_messages(query, 2), task=LLMTask.MULTI_QUERY)
    assert again.text == multi.text
    assert (await Augmenter(llm, cache=TTLCache()).generate("hyde", query)).source == "fake"


# --- retrieval contract extras that need a different corpus setup --------------------------------


async def test_sentence_window_without_document_text_cuts_the_window_from_the_chunk() -> None:
    # covers: F-RET-06
    corpus = contract.build_corpus()
    backend = MemorySearchBackend(corpus.chunks, contract.PROJECT_A)  # no document texts
    got = await get_strategy("sentence_window")(
        backend, contract.request(contract.SENTENCES["cooking.txt"][0], top_k=1, window=0)
    )
    assert got.status == "ok"
    assert got.chunks[0].metadata["window_source"] == "chunk"
    assert got.chunks[0].text == contract.SENTENCES["cooking.txt"][0]


async def test_invalid_augmentation_parameters_are_rejected() -> None:
    for kwargs, reason in (
        ({"variants": 0}, "invalid_variants"),
        ({"variants": 6}, "invalid_variants"),
        ({"window": 11}, "invalid_window"),
        ({"rrf_k": 0}, "invalid_rrf_k"),
    ):
        with pytest.raises(RetrievalError) as err:
            RetrievalRequest(query="q", **kwargs)  # type: ignore[arg-type]
        assert err.value.reason == reason


def test_rrf_fuse_uses_chunk_ids_and_one_based_ranks() -> None:
    # covers: F-RET-11
    from retrivex.retrieval.base import RetrievedChunk

    def chunk(n: int) -> RetrievedChunk:
        return RetrievedChunk(uuid.UUID(int=n), uuid.UUID(int=0), f"t{n}", 0, 2, {}, 0.0)

    fused = rrf_fuse([[chunk(1), chunk(2)], [chunk(2), chunk(3)]], k=60, top_k=3, stage="e")
    assert [c.chunk_id.int for c in fused] == [2, 1, 3]
    assert fused[0].score == pytest.approx(1 / 62 + 1 / 61)
    assert [c.rank for c in fused] == [1, 2, 3] and {c.stage for c in fused} == {"e"}


# --- the trace (X-TRC-01) ------------------------------------------------------------------------


def test_trace_collects_stages_and_marks_a_failed_one() -> None:
    # covers: X-TRC-01
    with Trace() as trace:
        with trace.stage("embed", dim=384) as stage:
            stage.model_call(provider="retrivex", model="hash", tokens=3, cost_usd=0.0)
        with trace.stage("augment") as stage:
            stage.model_call(provider="fake", model="fake", tokens=10, cost_usd=0.0)
        trace.skipped("rerank", "none requested")
        with pytest.raises(ValueError), trace.stage("retrieve"):
            raise ValueError("boom")
    assert [s.name for s in trace.stages] == ["embed", "augment", "rerank", "retrieve"]
    assert [s.status for s in trace.stages] == ["ok", "ok", "skipped", "failed"]
    assert trace.tokens == 13 and trace.cost_usd == 0.0
    data = trace.as_dict()
    assert data["total_ms"] >= 0 and data["stages"][0]["detail"] == {"dim": 384}
    assert data["stages"][0]["started"].endswith("+00:00")  # timezone-aware UTC
    with Trace() as unknown, unknown.stage("a") as stage:
        stage.model_call(provider="x", model="m", tokens=1, cost_usd=None)
    assert unknown.cost_usd is None  # an unknown price is never guessed


# --- query service helpers (F-QRY-01, F-QRY-02) --------------------------------------------------


def test_plan_method_shorthands_and_conflicts() -> None:
    # covers: F-QRY-01
    assert plan_method("mmr", None) == ("mmr", None, "mmr")
    assert plan_method("vector", "hyde") == ("semantic", "hyde", "semantic")
    assert plan_method("multi_query", None) == ("multi_query", "multi_query", "hybrid")
    assert plan_method("query_expansion", "expansion") == ("query_expansion", "expansion", "hybrid")
    with pytest.raises(RetrievalError) as conflict:
        plan_method("hyde", "multi_query")
    assert conflict.value.reason == "conflicting_augmentation"
    with pytest.raises(RetrievalError) as unknown:
        plan_method("nope", None)
    assert unknown.value.reason == "strategy_unknown"
    with pytest.raises(RetrievalError) as unavailable:
        plan_method("self_query", None)
    assert unavailable.value.reason == "strategy_unavailable"


def test_score_stats_and_the_hint() -> None:
    # covers: F-QRY-02
    stats = score_stats([0.2, 0.9, 0.5])
    assert (stats.count, stats.max, stats.min) == (3, 0.9, 0.2)
    assert stats.mean == pytest.approx(0.53333, abs=1e-4)
    assert stats.spread == pytest.approx(0.7) and stats.top_gap == pytest.approx(0.4)
    assert score_stats([]).max is None and score_stats([0.4]).top_gap is None
    assert "apart" in comparison_hint(stats, 100.0, "ok")
    assert "50%" in comparison_hint(stats, 50.0, "ok")
    assert "embed the project" in comparison_hint(score_stats([]), 0.0, "ok")
