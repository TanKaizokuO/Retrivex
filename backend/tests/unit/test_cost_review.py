"""Cost estimates against what the pipeline really sends (review A3, round R6a).

covers: F-CST-01, F-CST-02, F-CST-05
"""

import math
import uuid
from typing import Any

import httpx
import pytest
import respx

from retrivex.chunking import ChunkConfig
from retrivex.chunking import registry as chunkers
from retrivex.chunking.base import ChunkingContext, ContextOutcome, ContextRequest
from retrivex.cost import estimate
from retrivex.cost.pricing import chat_price
from retrivex.cost.rerank import RerankSpec, UnknownTechniqueError, rerank_cost
from retrivex.providers.embeddings.hash import HashEmbedder
from retrivex.providers.llm.base import Message
from retrivex.providers.llm.openai_compat import OpenAICompatLLM
from retrivex.providers.llm.prompts import (
    build_contextualize_messages,
    build_listwise_messages,
    build_pointwise_messages,
)
from retrivex.rerank.llm import window_starts
from retrivex.rerank.registry import available_names as reranker_names
from retrivex.rerank.registry import normalize
from retrivex.rerank.simple import DiversityReranker
from retrivex.retrieval.augment import Augmenter, TTLCache
from retrivex.retrieval.base import RetrievedChunk
from retrivex.retrieval.registry import available_names as retriever_names

SMALL = "text-embedding-3-small"
CHAT_URL = "https://llm.example.test/v1/chat/completions"
VOLUME = estimate.Volume(1_000_000, queries_per_month=1_000)


def graph(
    chunker: dict[str, Any] | None = None,
    retriever: dict[str, Any] | None = None,
    reranker: dict[str, Any] | None = None,
    generator: dict[str, Any] | None = None,
) -> dict[str, Any]:
    configs = {
        "chunker": chunker,
        "embedder": {"model": SMALL},
        "retriever": retriever,
        "reranker": reranker,
        "generator": {"model": "gpt-4o-mini"} if generator is None else generator,
    }
    return {
        "nodes": [
            {"id": f"{kind}-1", "type": kind, "config": config}
            for kind, config in configs.items()
            if config is not None
        ]
    }


def priced(g: dict[str, Any], **kwargs: Any) -> estimate.GraphCost:
    cost = estimate.pipeline_graph_cost(g, VOLUME, **kwargs)
    assert cost.status == "ok", cost.errors
    return cost


def tokens_of(messages: list[Message]) -> float:
    return sum(len(m.content) for m in messages) / 4


# --- A3-2: contextual ingestion input ------------------------------------------------------------


@pytest.mark.parametrize("doc_chars", [8_000, 200_000])
def test_contextual_input_tokens_are_close_to_the_prompts_really_sent(doc_chars: int) -> None:
    sent: list[float] = []

    def write(request: ContextRequest) -> ContextOutcome:
        messages = build_contextualize_messages(
            title=request.title,
            section=request.section,
            lead=request.lead,
            document=request.document,
            chunk=request.chunk,
        )
        sent.append(tokens_of(messages))
        return ContextOutcome("A context.", "openai", "gpt-4o-mini", 0.0)

    sentence = "The ledger records every shipment with its date and weight. "
    text = (sentence * (doc_chars // len(sentence) + 1))[:doc_chars]
    config = ChunkConfig(method="contextual", chunk_size=512, overlap=50)
    chunks = chunkers.get_spec("contextual").fn(  # type: ignore[misc]
        text, config, ChunkingContext(llm=write, title="Ledger")
    )
    result = estimate.ingestion(len(text), 512, 50, SMALL, True, "gpt-4o-mini")
    per_chunk = result.breakdown["contextual_input_tokens"] / result.estimated_chunks
    assert per_chunk == pytest.approx(sum(sent) / len(chunks), rel=0.25)


# --- A3-3: rerankers by method -------------------------------------------------------------------


@pytest.mark.parametrize("method", ["bm25", "flashrank", "rrf", "cross_encoder", "bge"])
def test_offline_rerankers_cost_nothing(method: str) -> None:
    cost = priced(graph(reranker={"primary": method}))
    assert cost.query is not None and cost.query.breakdown["rerank"] == 0.0


def test_llm_rerankers_are_priced_by_method_and_their_model() -> None:
    query = "q" * 120
    docs = ["d" * 512] * 20
    gpt = chat_price("gpt-4o")
    pointwise = sum(tokens_of(build_pointwise_messages(query, d)) for d in docs)
    listwise = sum(
        tokens_of(build_listwise_messages(query, docs[s : s + 10]))
        for s in window_starts(20, 10, 5)
    )
    for method, tokens in (("llm_pointwise", pointwise), ("llm_listwise", listwise)):
        reranker = {"primary": method, "model": "gpt-4o", "top_n": 20, "top_k": 5}
        cost = priced(graph(chunker={"chunk_size": 512}, reranker=reranker))
        assert cost.query is not None
        real = tokens * gpt.input_per_million / 1e6
        assert cost.query.breakdown["rerank"] == pytest.approx(real, rel=0.25)


def test_a_reranker_without_a_model_uses_the_utility_model() -> None:
    g = graph(reranker={"primary": "llm_pointwise"})
    free = priced(g, utility_model="fake")
    paid = priced(g, utility_model="gpt-4o")
    assert free.query is not None and paid.query is not None
    assert free.query.breakdown["rerank"] == 0.0 < paid.query.breakdown["rerank"]


def test_wrapping_rerankers_cost_what_they_wrap() -> None:
    def cost(method: str, **parameters: Any) -> float:
        spec = RerankSpec(method=method, model="gpt-4o", parameters=parameters)
        return rerank_cost(spec, utility_model="fake", embedding_model=SMALL)

    pointwise = cost("llm_pointwise")
    nested = {"method": "llm_pointwise", "model": "gpt-4o"}
    assert cost("llm") == pointwise
    assert cost("lost_in_middle") == 0.0
    assert cost("lost_in_middle", pre_reranker=nested) == pointwise
    assert cost("contextual") == 0.0 < pointwise < cost("contextual", base=nested)
    # the default cascade: bm25 keeps 20, then pointwise (at the utility model) sees those 20
    assert cost("cascade") == 0.0
    assert cost("cascade", stages=[{"method": "bm25", "keep": 5}, nested]) == pytest.approx(
        pointwise / 4
    )
    # diversity embeds the query and the 20 candidates of 512 characters
    assert cost("diversity") == pytest.approx((30 + 20 * 128) * 0.02 / 1e6)
    with pytest.raises(UnknownTechniqueError):
        cost("llm_pairwise")


def test_listwise_calls_match_the_sliding_window() -> None:
    def cost(candidates: int) -> float:
        spec = RerankSpec("llm_listwise", model="gpt-4o", candidates=candidates)
        return rerank_cost(spec, utility_model="fake", embedding_model=SMALL)

    for n in range(10, 41):
        assert cost(n) / cost(10) == pytest.approx(len(window_starts(n, 10, 5))), n


# --- A3-4 and A3-9 (parent_document): what the generator receives --------------------------------


def passages(g: dict[str, Any]) -> tuple[int, int]:
    cost = priced(g)
    assert cost.query is not None
    return cost.query.top_k, cost.query.avg_chunk_tokens


def test_generation_follows_the_reranker_and_the_context_limits() -> None:
    assert passages(graph()) == (5, 128)
    assert passages(graph(retriever={"top_k": 40}, generator={"context_chunks": 3})) == (3, 128)
    reranker = {"primary": "bm25", "top_n": 30, "top_k": 8}
    wide = {"model": "gpt-4o-mini", "context_chunks": 20, "context_chars": 4000}
    assert passages(graph({"chunk_size": 2000}, {}, reranker, wide)) == (8, 500)
    assert passages(graph({"chunk_size": 2000})) == (5, 150)  # cut to 600 characters
    assert passages(graph(generator={"context_chars": 40})) == (5, 10)


def test_passages_wider_than_a_chunk_are_priced_as_such() -> None:
    chunker = {"chunk_size": 200}
    assert passages(graph(chunker)) == (5, 50)
    assert passages(graph(chunker, {"primary": "parent_document"})) == (5, 150)
    wide = {"context_chars": 4000}
    parent = {"primary": "parent_document", "parent_size": 1000}
    assert passages(graph(chunker, parent, generator=wide)) == (5, 250)
    ensemble = {"primary": "ensemble", "children": ["keyword", "parent_document"]}
    assert passages(graph(chunker, ensemble, generator=wide)) == (5, 500)
    assert passages(graph(chunker, {"primary": "sentence_window"}))[1] == 150


# --- A3-5: a P24-shaped config is never priced as plain ------------------------------------------


def test_strings_and_primary_count_as_the_technique_they_name() -> None:
    plain = priced(graph(retriever={"primary": "hybrid"}))
    hyde = priced(graph(retriever={"primary": "hybrid", "augmentation": ["hyde"]}))
    for retriever in ({"augmentation": "hyde"}, {"primary": "hyde"}):
        assert priced(graph(retriever=retriever)).query == hyde.query
    assert hyde.monthly_query_cost > plain.monthly_query_cost
    expansion = priced(graph(retriever={"augmentation": "query_expansion"}))
    assert expansion.query is not None and expansion.query.augmentation == ["expansion"]
    contextual = priced(graph({"primary": "contextual", "base_method": "recursive"}))
    assert contextual.ingestion is not None and contextual.ingestion.contextual_chunking
    number = priced(graph({"chunk_size": "1024"}))
    assert number.ingestion is not None and number.ingestion.chunk_size == 1024


@pytest.mark.parametrize(
    ("stage", "config"),
    [
        ("chunker", {"primary": "agentic"}),
        ("retriever", {"primary": "self_query"}),
        ("retriever", {"augmentation": "step_back"}),
        ("retriever", {"augmentation": 3}),
        ("reranker", {"primary": "llm_pairwise"}),
        ("reranker", {"primary": "magic"}),
    ],
)
def test_an_unknown_technique_is_unpriced(stage: str, config: dict[str, Any]) -> None:
    cost = estimate.pipeline_graph_cost(graph(**{stage: config}), VOLUME)
    assert cost.status == "unpriced" and cost.query is None
    assert [(e["node_id"], e["code"]) for e in cost.errors] == [(f"{stage}-1", "UNKNOWN_TECHNIQUE")]


def test_an_unusable_number_is_noted() -> None:
    cost = priced(graph({"chunk_size": "big"}))
    assert cost.ingestion is not None and cost.ingestion.chunk_size == 512
    assert any("chunker.chunk_size" in note for note in cost.notes)


def test_the_technique_lists_cover_the_registries() -> None:
    assert {s.name for s in chunkers.list_specs()} <= estimate.CHUNKING_METHODS
    assert set(retriever_names()) <= estimate.RETRIEVAL_METHODS
    for name in reranker_names():
        rerank_cost(RerankSpec(normalize(name)), utility_model="fake", embedding_model=SMALL)


# --- A3-6: contexts and augmentations run on the utility model -----------------------------------


def test_the_generator_model_does_not_price_contexts_or_augmentations() -> None:
    def cost(model: str) -> estimate.GraphCost:
        g = graph({"contextual": True}, {"augmentation": ["hyde"]}, generator={"model": model})
        return priced(g, utility_model="gpt-4o-mini")

    cheap, dear = cost("gpt-4o-mini"), cost("gpt-4o")
    assert cheap.ingestion == dear.ingestion
    assert cheap.query is not None and dear.query is not None
    assert cheap.query.breakdown["augmentation_llm"] == dear.query.breakdown["augmentation_llm"]
    assert dear.query.breakdown["generation"] > cheap.query.breakdown["generation"]
    free = priced(
        graph({"contextual": True}, generator={"model": "fake"}), utility_model="gpt-4o-mini"
    )
    assert free.ingestion is not None and free.ingestion.contextual_chunking_cost > 0

    [compared] = estimate.compare(
        1_000_000,
        [{"contextual_chunking": True, "llm_model": "gpt-4o"}],
        utility_model="gpt-4o-mini",
    )
    assert compared.ingestion.llm_model == "gpt-4o-mini"


# --- A3-7: what is embedded ----------------------------------------------------------------------


def embedded(**kwargs: Any) -> float:
    return float(
        estimate.ingestion(10_000, 500, 100, SMALL, **kwargs).breakdown["embedding_tokens"]
    )


def test_embedding_tokens_count_everything_that_is_embedded() -> None:
    chunks = math.ceil(10_000 / 400)
    assert embedded() == (10_000 + (chunks - 1) * 100) / 4
    assert embedded(method="semantic") == 2 * 10_000 / 4  # sentences, then chunks
    assert embedded(method="sentence_window", window=3, window_overlap=1) == 10_000 * 1.5 / 4
    assert embedded(contextual=True) == embedded() + chunks * 100
    semantic = priced(graph({"primary": "semantic", "chunk_size": 500}))
    assert semantic.ingestion is not None
    assert semantic.ingestion.breakdown["embedding_tokens"] == 2 * VOLUME.doc_char_count / 4


# --- A3-9: tiny paid work is not free ------------------------------------------------------------


def test_a_tiny_paid_job_is_not_shown_as_zero() -> None:
    assert estimate.ingestion(10, embedding_model=SMALL).total_ingestion_cost > 0
    assert estimate.ingestion(10, embedding_model="retrivex-hash-384").total_ingestion_cost == 0.0
    cost = estimate.pipeline_graph_cost(
        graph(generator={"model": "fake"}), estimate.Volume(10, queries_per_month=1)
    )
    assert cost.monthly_query_cost > 0 and cost.estimated_cost > 0


# --- A3-8: unknown cost is None, and no partial sum ----------------------------------------------


def llm() -> OpenAICompatLLM:
    return OpenAICompatLLM(
        base_url="https://llm.example.test/v1", api_key="sk-test", default_model="gpt-4o-mini"
    )


def reply(content: str, usage: dict[str, Any] | None) -> httpx.Response:
    body: dict[str, Any] = {
        "model": "gpt-4o-mini",
        "choices": [{"message": {"role": "assistant", "content": content}}],
    }
    if usage is not None:
        body["usage"] = usage
    return httpx.Response(200, json=body)


@pytest.mark.parametrize("usage", [None, {}, {"prompt_tokens": 12}])
@respx.mock
async def test_a_reply_without_usage_has_an_unknown_cost(usage: dict[str, Any] | None) -> None:
    respx.post(CHAT_URL).mock(return_value=reply("hello", usage))
    result = await llm().complete([Message("user", "hi")])
    assert result.cost_usd is None
    augmented = await Augmenter(llm(), cache=TTLCache()).generate("hyde", "what is a ledger", 3)
    assert augmented.calls == 1 and augmented.cost_usd is None


@respx.mock
async def test_a_failed_or_unusable_augmentation_is_not_free() -> None:
    respx.post(CHAT_URL).respond(400, json={"error": {"message": "no"}})
    failed = await Augmenter(llm(), cache=TTLCache()).generate("hyde", "what is a ledger", 3)
    assert failed.calls == 1 and failed.cost_usd is None
    usage = {"prompt_tokens": 1_000_000, "completion_tokens": 0}
    respx.post(CHAT_URL).mock(return_value=reply("[]", usage))  # billed, but no variants in it
    augmenter = Augmenter(llm(), cache=TTLCache())
    unusable = await augmenter.generate("multi_query", "what is a ledger", 3)
    assert unusable.status != "ok" and unusable.cost_usd == pytest.approx(0.15)


async def test_diversity_reports_what_its_embeddings_cost() -> None:
    class Paid(HashEmbedder):
        provider = "openai"
        price_per_million_tokens = 100.0

    chunks = [RetrievedChunk(uuid.uuid4(), uuid.uuid4(), "alpha " * 40, 0, 240, {}, 1.0)]
    result = await DiversityReranker(Paid("retrivex-hash-384", 384)).rerank("alpha", chunks, 1)
    assert result.usage.cost_usd == pytest.approx(result.usage.prompt_tokens * 100 / 1e6)
    assert result.usage.prompt_tokens == 2 + 60
    free = await DiversityReranker(HashEmbedder("retrivex-hash-384", 384)).rerank(
        "alpha", chunks, 1
    )
    assert free.usage.cost_usd == 0.0 and free.usage.calls == 0
