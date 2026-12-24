"""Cost estimates with worked numbers (all prices from the dated table).

covers: F-CST-01, F-CST-02, F-CST-03, F-CST-04, F-CST-05
"""

import pytest
from pydantic import ValidationError

from retrivex.cost import estimate
from retrivex.cost.pricing import (
    CHAT_PRICES,
    EMBEDDING_PRICES,
    PRICES_AS_OF,
    PRICES_VERIFIED,
    UnknownModelError,
    chat_price,
    embedding_price,
    pricing_catalogue,
)
from retrivex.providers.embeddings.catalogue import MODEL_SPECS
from retrivex.providers.llm.base import CHAT_PRICES_PER_MILLION, Usage, estimate_cost
from retrivex.schemas.cost import CompareConfig, CompareRequest


def test_ingestion_worked_example() -> None:
    # 10,000 chars, stride 462 -> ceil(21.65) = 22 chunks; 21 of them repeat 50 characters, so
    # (10,000 + 1,050) / 4 = 2,762.5 embedded tokens at $0.02/1M = $0.000055.
    r = estimate.ingestion(10_000, 512, 50, "text-embedding-3-small", False, None)
    assert r.estimated_chunks == 22
    assert r.estimated_tokens == 2500
    assert r.breakdown["embedding_tokens"] == 2762.5
    assert r.embedding_cost == pytest.approx(0.000055)
    assert r.contextual_chunking_cost == 0.0
    assert r.total_ingestion_cost == pytest.approx(0.000055)


def test_ingestion_contextual_sends_the_document_with_each_chunk() -> None:
    r = estimate.ingestion(10_000, 512, 50, "text-embedding-3-small", True, "gpt-4o-mini")
    # per chunk (10,000 + 512 + 600) / 4 = 2,778 in and 100 out:
    # 22 * (2778 * 0.15 + 100 * 0.60) / 1e6 = 0.010487
    assert r.contextual_chunking_cost == pytest.approx(0.010487)
    # the 22 contexts are embedded too: (2,762.5 + 2,200) * 0.02 / 1e6 = 0.000099
    assert r.total_ingestion_cost == pytest.approx(0.010587)
    assert r.breakdown["contextual_input_tokens"] == 22 * 2778
    assert r.breakdown["contextual_output_tokens"] == 22 * 100
    assert r.llm_model == "gpt-4o-mini"


def test_ingestion_rounds_to_six_decimals() -> None:
    r = estimate.ingestion(1_000_000, 512, 50, "text-embedding-3-large", True, "gpt-4o")
    assert r.total_ingestion_cost == round(r.total_ingestion_cost, 6)


@pytest.mark.parametrize("model", ["retrivex-hash-384", "all-MiniLM-L6-v2", "bge-m3"])
def test_free_embedders_cost_zero(model: str) -> None:
    assert estimate.ingestion(50_000, 512, 50, model).total_ingestion_cost == 0.0


def test_fake_llm_costs_zero() -> None:
    r = estimate.ingestion(10_000, 512, 50, "retrivex-hash-384", True, "fake")
    assert r.contextual_chunking_cost == 0.0
    assert estimate.query(llm_model="fake", embedding_model="retrivex-hash-384").per_query_cost == 0


def test_unknown_models_raise_never_zero() -> None:
    with pytest.raises(UnknownModelError) as emb:
        estimate.ingestion(10_000, 512, 50, "made-up-embedder")
    assert emb.value.kind == "embedding" and emb.value.model == "made-up-embedder"
    with pytest.raises(UnknownModelError):
        estimate.ingestion(10_000, 512, 50, "text-embedding-3-small", True, "made-up-llm")
    with pytest.raises(UnknownModelError):
        estimate.query(llm_model="made-up-llm")
    with pytest.raises(UnknownModelError):
        embedding_price("")


def test_unused_llm_is_not_priced() -> None:
    # No contextual chunking: the (unknown) LLM is irrelevant.
    r = estimate.ingestion(1_000, 512, 50, "text-embedding-3-small", False, "whatever")
    assert r.llm_model is None


def test_query_generation_input_is_1030_tokens() -> None:
    r = estimate.query(5, 200, "text-embedding-3-small", llm_model="gpt-4o-mini")
    assert r.generation_input_tokens == 5 * 200 + 30 == 1030
    # embed 30 * .02 = 0.6; gen 1030 * .15 + 200 * .6 = 154.5 + 120 = 274.5 (per 1e6)
    assert r.breakdown["query_embedding"] == pytest.approx(6e-7)
    assert r.breakdown["generation"] == pytest.approx(0.0002745)
    assert r.breakdown["rerank"] == 0.0
    assert r.per_query_cost == pytest.approx(0.0002751)


def test_query_rerank_adds_a_tenth_of_a_cent() -> None:
    base = estimate.query(5, 200, "text-embedding-3-small")
    with_rerank = estimate.query(5, 200, "text-embedding-3-small", rerank=True)
    assert with_rerank.per_query_cost - base.per_query_cost == pytest.approx(0.001)


def test_query_monthly_projections_1k_and_10k() -> None:
    r = estimate.query(5, 200, "text-embedding-3-small")
    assert [(p.queries, p.total_cost) for p in r.monthly] == [
        (1_000, pytest.approx(0.2751)),
        (10_000, pytest.approx(2.751)),
    ]


def test_query_custom_monthly_volume_is_added_once() -> None:
    r = estimate.query(queries_per_month=50_000)
    assert [p.queries for p in r.monthly] == [1_000, 10_000, 50_000]
    assert [p.queries for p in estimate.query(queries_per_month=1_000).monthly] == [1_000, 10_000]


def test_hyde_and_multi_query_token_counts() -> None:
    hyde = estimate.query(5, 200, "text-embedding-3-small", augmentation=["hyde"])
    # LLM 30 * .15 + 200 * .6 = 124.5; embedding 200 * .02 = 4 (per 1e6)
    assert hyde.breakdown["augmentation_llm"] == pytest.approx(0.0001245)
    assert hyde.breakdown["augmentation_embedding"] == pytest.approx(4e-6)
    multi = estimate.query(5, 200, "text-embedding-3-small", augmentation=["multi_query"])
    assert multi.breakdown["augmentation_llm"] == pytest.approx(0.0000585)  # 4.5 + 90 * .6 = 58.5
    assert multi.breakdown["augmentation_embedding"] == pytest.approx(1.8e-6)  # 3 * 30 tokens


def test_duplicate_augmentation_counts_once() -> None:
    once = estimate.query(augmentation=["hyde"])
    twice = estimate.query(augmentation=["hyde", "hyde"])
    assert once.per_query_cost == twice.per_query_cost


def test_unknown_augmentation_rejected() -> None:
    with pytest.raises(ValueError, match="unknown augmentation"):
        estimate.query(augmentation=["nope"])


def test_retrieval_only_query_skips_the_llm() -> None:
    r = estimate.query(5, 200, "text-embedding-3-small", llm_model="made-up", generate=False)
    assert r.generation_input_tokens is None and r.llm_model is None
    assert r.per_query_cost == pytest.approx(6e-7)


def test_compare_returns_results_in_input_order_with_defaults() -> None:
    out = estimate.compare(
        10_000,
        [{"chunk_size": 256, "overlap": 0}, {}, {"embedding_model": "text-embedding-3-large"}],
    )
    assert [r.index for r in out] == [0, 1, 2]
    assert out[0].ingestion.estimated_chunks == 40  # ceil(10000 / 256)
    assert out[1].config["embedding_model"] == "text-embedding-3-small"
    assert out[1].config["llm_model"] == "gpt-4o-mini"
    assert out[1].ingestion.estimated_chunks == 22
    assert out[2].ingestion.total_ingestion_cost > out[1].ingestion.total_ingestion_cost


def test_compare_needs_at_least_one_config() -> None:
    with pytest.raises(ValueError):
        estimate.compare(10_000, [])


def test_graph_cost_follows_the_configured_embedder() -> None:
    graph = {
        "nodes": [
            {"id": "s", "type": "source", "config": {}},
            {"id": "c", "type": "chunker", "config": {"chunk_size": 512, "overlap": 50}},
            {"id": "e", "type": "embedder", "config": {"model": "text-embedding-3-small"}},
            {"id": "r", "type": "retriever", "config": {"top_k": 5}},
            {"id": "g", "type": "generator", "config": {"model": "gpt-4o-mini"}},
        ]
    }
    cost = estimate.pipeline_graph_cost(graph, estimate.Volume(10_000, 1_000))
    assert cost.status == "ok" and cost.ingestion is not None
    assert cost.ingestion.embedding_cost == pytest.approx(0.000055)
    # 5 chunks of 512 characters (128 tokens): 670 in and 200 out, plus the query embedding.
    assert cost.monthly_query_cost == pytest.approx(0.2211)
    assert cost.estimated_cost == pytest.approx(0.221155)  # not the old fixed 0.10
    large = {"nodes": [dict(n) for n in graph["nodes"]]}
    large["nodes"][2] = {
        "id": "e",
        "type": "embedder",
        "config": {"model": "text-embedding-3-large"},
    }
    big = estimate.pipeline_graph_cost(large, estimate.Volume(10_000, 1_000))
    assert big.ingestion is not None
    assert big.ingestion.embedding_cost == pytest.approx(0.000359, abs=1e-6)  # 2762.5 * .13 / 1e6
    assert big.estimated_cost > cost.estimated_cost


def test_graph_cost_reranker_and_no_generator() -> None:
    nodes = [
        {"id": "e", "type": "embedder", "config": {"model": "retrivex-hash-384"}},
        {"id": "x", "type": "reranker", "config": {}},
    ]
    cost = estimate.pipeline_graph_cost({"nodes": nodes}, estimate.Volume(1_000, 100))
    assert cost.query is not None
    assert cost.query.per_query_cost == pytest.approx(0.001)
    assert cost.notes == ["no generator node: generation is not priced"]


def test_graph_cost_unpriced_is_explicit_not_zero() -> None:
    no_embedder = estimate.pipeline_graph_cost({"nodes": []}, estimate.Volume(1_000))
    assert no_embedder.status == "unpriced" and no_embedder.errors[0]["code"] == "NO_EMBEDDER"
    no_model = estimate.pipeline_graph_cost(
        {"nodes": [{"id": "e", "type": "embedder", "config": {}}]}, estimate.Volume(1_000)
    )
    assert no_model.errors[0]["code"] == "MODEL_NOT_SET"
    unknown = estimate.pipeline_graph_cost(
        {"nodes": [{"id": "e", "type": "embedder", "config": {"model": "nope"}}]},
        estimate.Volume(1_000),
    )
    assert unknown.status == "unpriced"
    assert unknown.errors[0]["node_id"] == "e" and unknown.errors[0]["code"] == "UNKNOWN_MODEL"


def test_pricing_catalogue_is_dated_and_unverified() -> None:
    body = pricing_catalogue()
    assert body["prices_as_of"] == PRICES_AS_OF == "2026-12-01"
    assert body["verified"] is PRICES_VERIFIED is False
    assert body["rerank"]["price_per_1000_searches"] == pytest.approx(1.0)
    assert {m["model"] for m in body["embedding_models"]} == set(EMBEDDING_PRICES)
    assert {m["model"] for m in body["llm_models"]} == set(CHAT_PRICES)


def test_embedding_catalogue_and_price_table_agree() -> None:
    """Every instantiable embedding model is priced, with the same price as its catalogue entry."""
    for spec in MODEL_SPECS:
        assert embedding_price(spec.id) == (spec.cost_per_million_tokens or 0.0), spec.id


def test_llm_provider_table_is_the_cost_table() -> None:
    assert CHAT_PRICES_PER_MILLION is CHAT_PRICES
    price = chat_price("gpt-4o-mini")
    assert (price.input_per_million, price.output_per_million) == (0.15, 0.60)
    assert estimate_cost("gpt-4o-mini", Usage(1_000_000, 1_000_000)) == pytest.approx(0.75)
    assert estimate_cost("not-priced", Usage(10, 10)) is None


def test_aliases() -> None:
    assert embedding_price("cohere-embed-v4") == embedding_price("embed-v4.0") == 0.10


def test_compare_accepts_at_most_twenty_configs() -> None:
    """One request must not be able to build an unbounded response (review A3-1)."""
    assert len(CompareRequest(doc_char_count=1, configs=[CompareConfig()] * 20).configs) == 20
    with pytest.raises(ValidationError, match=r"too_long|at most 20"):
        CompareRequest(doc_char_count=1, configs=[CompareConfig()] * 21)
