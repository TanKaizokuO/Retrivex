"""Pipeline graph schema, validation, cost view and the linear builder.

covers: F-PIP-08, F-CST-05, F-UI-38
"""

import uuid
from itertools import pairwise
from typing import Any

import pytest
from pydantic import ValidationError

from retrivex.chunking.base import ChunkConfig
from retrivex.config import Settings
from retrivex.cost.estimate import AUGMENTATION_TOKENS, Volume, compare, pipeline_graph_cost
from retrivex.db.models import chunk as chunk_model
from retrivex.pipeline.build import linear_graph
from retrivex.pipeline.schema import CONFIG_MODELS, ChunkerConfig, FiltersConfig, PipelineGraph
from retrivex.pipeline.validate import (
    INDEXED_DIMENSIONS,
    RULES,
    ValidationReport,
    cost_view,
    parse_graph,
    rules_dict,
    validate_graph,
)
from retrivex.recommend import vocabulary
from retrivex.retrieval.augment import AUGMENTED_STRATEGIES
from retrivex.schemas.query import QueryFilters


def make_settings(**values: Any) -> Settings:
    base: dict[str, Any] = {"llm_provider": "fake", "OPENAI_API_KEY": None, "COHERE_API_KEY": None}
    return Settings(_env_file=None, **{**base, **values})


SETTINGS = make_settings()
VOCAB = vocabulary.build(SETTINGS)
VOLUME = Volume(10_000, 1_000)


def node(node_id: str, kind: str, **config: Any) -> dict[str, Any]:
    return {"id": node_id, "type": kind, "config": config}


def edge(source: str, target: str) -> dict[str, str]:
    return {"source": source, "target": target}


def linear(**configs: Any) -> tuple[list[Any], list[Any]]:
    raw = linear_graph(**configs).model_dump(mode="json")
    return raw["nodes"], raw["edges"]


def check(
    nodes: list[Any], edges: list[Any], settings: Settings = SETTINGS, raw_settings: Any = None
) -> ValidationReport:
    graph, issues = parse_graph(nodes, edges, raw_settings)
    return validate_graph(graph, vocabulary.build(settings), settings, VOLUME, issues)


def check_config(kind: str, settings: Settings = SETTINGS, /, **config: Any) -> ValidationReport:
    """The linear graph with one node's config replaced."""
    nodes, edges = linear()
    for item in nodes:
        if item["type"] == kind:
            item["config"] = config
    return check(nodes, edges, settings)


def codes(report: ValidationReport) -> list[str]:
    return [issue.code for issue in report.errors]


def found(report: ValidationReport) -> list[tuple[str, str | None, str | None]]:
    return [(i.code, i.node_id, i.field) for i in report.errors]


# --- the builder and the shape of a graph ------------------------------------------------------


def test_linear_graph_is_valid_and_green() -> None:
    graph = linear_graph()
    assert [n.id for n in graph.nodes] == [
        "source-1", "chunker-1", "embedder-1", "vector_store-1",
        "retriever-1", "reranker-1", "generator-1",
    ]  # fmt: skip
    assert [n.position.x for n in graph.nodes] == [0, 260, 520, 780, 1040, 1300, 1560]
    report = validate_graph(graph, VOCAB, SETTINGS, VOLUME)
    assert (report.valid, report.health, report.errors, report.warnings) == (True, "green", [], [])


def test_without_vector_store_and_reranker_it_is_still_valid() -> None:
    nodes, _ = linear(reranker=False)
    nodes = [n for n in nodes if n["type"] != "vector_store"]
    ids = [n["id"] for n in nodes]
    report = check(nodes, [edge(a, b) for a, b in pairwise(ids)])
    assert (report.valid, report.health) == (True, "green")


def test_no_reranker_is_a_missing_node_and_never_a_method() -> None:
    graph = linear_graph(reranker=False)
    assert [n.id for n in graph.nodes if n.id.startswith("reranker")] == []
    assert len(graph.nodes) == 6
    assert validate_graph(graph, VOCAB, SETTINGS, VOLUME).valid
    none = vocabulary.NONE_RERANKER
    for config in (
        {"primary": none},
        {"primary": "NONE"},
        {"techniques": [{"id": "bm25"}, {"id": none, "enabled": False}]},
    ):
        with pytest.raises(ValidationError, match="not a reranker method"):
            linear_graph(reranker=config)
        assert codes(check_config("reranker", **config)) == ["invalid_config"]
    for config in (
        {"primary": "lost_in_middle", "parameters": {"pre_reranker": none}},
        {"primary": "cascade", "parameters": {"stages": [{"method": none, "keep": 3}]}},
    ):
        assert codes(check_config("reranker", **config)) == ["invalid_parameters"]


def test_defaults_are_filled_in() -> None:
    graph = PipelineGraph.model_validate({"nodes": [node("c", "chunker"), node("r", "retriever")]})
    chunker, retriever = (n["config"] for n in graph.model_dump(mode="json")["nodes"])
    assert (chunker["primary"], chunker["chunk_size"], chunker["overlap"]) == ("recursive", 512, 50)
    assert [row["id"] for row in chunker["techniques"]] == ["recursive"]
    assert (retriever["primary"], retriever["top_k"], retriever["fetch_k"]) == ("hybrid", None, 20)
    assert graph.settings.queries_per_month == 1000


def test_a_stored_graph_reads_back_the_same() -> None:
    source = {"mode": "documents", "document_ids": [str(uuid.UUID(int=1))]}
    graph = linear_graph(source=source)
    assert PipelineGraph.model_validate(graph.model_dump(mode="json")) == graph


def test_the_graph_refuses_duplicate_ids_and_unknown_endpoints() -> None:
    with pytest.raises(ValidationError, match="node ids must be unique"):
        PipelineGraph.model_validate({"nodes": [node("a", "source"), node("a", "chunker")]})
    with pytest.raises(ValidationError, match="must join two nodes"):
        PipelineGraph.model_validate({"nodes": [node("a", "source")], "edges": [edge("a", "b")]})
    with pytest.raises(ValidationError):
        PipelineGraph.model_validate({"nodes": [node("a\n", "source")]})


# --- loose reading -----------------------------------------------------------------------------


def test_unknown_type_is_named_and_does_not_hide_other_errors() -> None:
    nodes, edges = linear()
    nodes[1] = node("chunker-1", "splitter")
    nodes[2] = node("embedder-1", "embedder", model="nope")
    nodes.append("junk")
    report = check(nodes, edges)
    unknown = [i for i in report.errors if i.code == "unknown_node_type"]
    assert [i.node_id for i in unknown] == ["chunker-1"]
    assert "'splitter'" in unknown[0].message
    assert {"unknown_model", "invalid_node", "missing_node"} <= set(codes(report))
    assert "unknown_edge_endpoint" not in codes(report)  # the left-out node is already reported


def test_an_invalid_config_keeps_the_node_in_the_structure() -> None:
    nodes, edges = linear()
    nodes[1]["config"] = {"chunk_size": "many", "surprise": 1}
    nodes[2]["config"] = {"model": "nope"}
    report = check(nodes, edges)
    assert sorted(found(report)) == [
        ("invalid_config", "chunker-1", "chunk_size"),
        ("invalid_config", "chunker-1", "surprise"),
        ("unknown_model", "embedder-1", "model"),
    ]


def test_bad_edges_ids_and_settings() -> None:
    nodes, edges = linear()
    edges += [edge("source-1", "ghost"), {"source": "source-1"}, edges[0]]
    nodes.append(node("source-1", "source"))
    report = check(nodes, edges, raw_settings={"queries_per_month": 0})
    assert sorted(codes(report)) == [
        "duplicate_edge",
        "duplicate_node_id",
        "invalid_config",
        "invalid_edge",
        "unknown_edge_endpoint",
    ]
    assert [i.field for i in report.errors if i.code == "invalid_config"] == [
        "settings.queries_per_month"
    ]


@pytest.mark.parametrize(("nodes", "edges"), [(31, 0), (0, 61)])
def test_too_large(nodes: int, edges: int) -> None:
    graph, issues = parse_graph(
        [node(f"n{i}", "source") for i in range(nodes)], [edge("a", "b")] * edges
    )
    assert graph is None and [i.code for i in issues] == ["too_large"]
    report = validate_graph(graph, VOCAB, SETTINGS, VOLUME, issues)
    assert (report.valid, report.estimated_cost["status"]) == (False, "unpriced")
    assert report.estimated_cost["total"] is None
    assert report.estimated_cost["per_query_breakdown"] is None


@pytest.mark.parametrize("bad", ["a\x00b", "a\ud800b"])
def test_unstorable_strings_are_refused(bad: str) -> None:
    nodes, edges = linear()
    nodes[0]["label"] = bad
    nodes[1]["config"] = {"techniques": [{"id": "recursive", "reasoning": bad}]}
    nodes[5]["config"] = {"parameters": {bad: 1}}
    report = check(nodes, edges)
    assert sorted(found(report)) == [
        ("invalid_config", "chunker-1", "techniques"),
        ("invalid_config", "reranker-1", "parameters"),
        ("invalid_node", "source-1", "label"),
    ]
    str(report.as_dict()).encode()  # nothing unencodable is echoed
    with pytest.raises(ValidationError):
        linear_graph(generator={"system_prompt": bad})


def test_non_finite_numbers_are_refused() -> None:
    with pytest.raises(ValidationError):
        linear_graph(retriever={"filters": {"metadata": {"score": float("nan")}}})


def test_very_deep_values_are_refused() -> None:
    value: dict[str, Any] = {}
    for _ in range(300):
        value = {"a": value}
    nodes, edges = linear()
    nodes[5]["config"] = {"parameters": value}
    assert found(check(nodes, edges)) == [("invalid_config", "reranker-1", "parameters")]
    shallow = {"a": {"b": {"c": [1]}}}
    graph = linear_graph(retriever={"filters": {"metadata": shallow}})
    assert graph.model_dump(mode="json")


# --- structure ---------------------------------------------------------------------------------


def test_cycle_and_self_loop_name_one_node_each() -> None:
    nodes, edges = linear()
    report = check(nodes, [*edges, edge("generator-1", "chunker-1")])
    assert codes(report).count("cycle") == 1
    report = check(nodes, [*edges, edge("retriever-1", "retriever-1")])
    assert [i.node_id for i in report.errors if i.code == "cycle"] == ["retriever-1"]
    assert "edge_not_allowed" not in codes(report)


@pytest.mark.parametrize("kind", ["source", "chunker", "embedder", "retriever", "generator"])
def test_missing_node(kind: str) -> None:
    nodes, edges = linear()
    gone = f"{kind}-1"
    report = check(
        [n for n in nodes if n["id"] != gone],
        [e for e in edges if gone not in (e["source"], e["target"])],
    )
    assert any(i.code == "missing_node" and kind in i.message for i in report.errors)


@pytest.mark.parametrize("kind", ["source", "chunker"])
def test_only_one_source_and_chunker(kind: str) -> None:
    nodes, edges = linear()
    report = check([*nodes, node("second", kind)], edges)
    assert ("too_many_nodes_of_type", "second", None) in found(report)


def test_a_merge_is_refused_and_a_branch_is_not() -> None:
    nodes, edges = linear()
    report = check(nodes, [*edges, edge("retriever-1", "generator-1")])
    assert found(report) == [("too_many_inputs", "generator-1", None)]
    branch = [*nodes, node("generator-2", "generator")]
    report = check(branch, [*edges, edge("retriever-1", "generator-2")])
    assert report.valid
    assert any("first of each" in note for note in report.estimated_cost["notes"])


def test_an_island_and_a_dead_end() -> None:
    nodes, edges = linear()
    report = check([*nodes, node("island", "retriever")], edges)
    assert found(report) == [("unreachable", "island", None)]
    report = check([*nodes, node("end", "retriever")], [*edges, edge("embedder-1", "end")])
    assert found(report) == [("no_path_to_generator", "end", None)]


def test_shortcuts_to_the_generator_are_not_allowed() -> None:
    nodes, edges = linear()
    for source in ("source-1", "chunker-1"):
        report = check(nodes, [*edges, edge(source, "generator-1")])
        assert "edge_not_allowed" in codes(report)


def test_exactly_the_contract_pairs_are_accepted() -> None:
    accepted = {
        ("source", "chunker"), ("chunker", "embedder"), ("embedder", "vector_store"),
        ("embedder", "retriever"), ("vector_store", "retriever"), ("retriever", "reranker"),
        ("retriever", "generator"), ("reranker", "generator"),
    }  # fmt: skip
    for source in RULES:
        for target in RULES:
            report = check([node("a", source), node("b", target)], [edge("a", "b")])
            assert ("edge_not_allowed" not in codes(report)) == ((source, target) in accepted)


def test_rules_cover_the_node_types_in_order() -> None:
    names = [name for name, _ in vocabulary.NODE_TYPES]
    assert list(CONFIG_MODELS) == names == list(RULES)
    rules = rules_dict()
    assert [n["type"] for n in rules["node_types"]] == names
    assert rules["node_types"][0] == {
        "type": "source",
        "label": "Source documents",
        "group": "Source",
        "min": 1,
        "max": 1,
        "max_inputs": 0,
    }
    assert rules["limits"] == {"max_nodes": 30, "max_edges": 60}
    assert len(rules["edges"]) == 8
    schemas = [n["config_schema"] for n in VOCAB.as_dict()["node_types"]]
    assert len(schemas) == 7
    assert schemas == [model.model_json_schema() for model in CONFIG_MODELS.values()]


# --- config rules ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "config", "where"),
    [
        ("chunker", {"chunk_size": 200, "overlap": 200}, "overlap"),
        ("reranker", {"top_n": 3, "top_k": 4}, "top_k"),
        ("chunker", {"primary": "sentence", "techniques": [{"id": "recursive"}]}, "primary"),
        ("retriever", {"techniques": [{"id": "hybrid", "enabled": False}]}, "primary"),
        ("retriever", {"techniques": [{"id": "hybrid"}, {"id": "hybrid"}]}, "techniques"),
        ("source", {"mode": "documents"}, "document_ids"),
        ("source", {"document_ids": ["00000000-0000-0000-0000-000000000001"]}, "document_ids"),
        ("source", {"path": "/etc/passwd"}, "path"),
    ],
)
def test_refused_configs(kind: str, config: dict[str, Any], where: str) -> None:
    assert found(check_config(kind, **config)) == [("invalid_config", f"{kind}-1", where)]


def _accepts(model: type[ChunkConfig] | type[ChunkerConfig], values: dict[str, Any]) -> bool:
    try:
        model(**values)
    except ValidationError:
        return False
    return True


@pytest.mark.parametrize(
    ("config", "accepted"),
    [
        ({"chunk_size": 512, "overlap": 256}, True),
        ({"chunk_size": 512, "overlap": 257}, False),
        ({"chunk_size": 100}, True),
        ({"chunk_size": 99}, False),  # the default overlap of 50 is over half
        ({"chunk_size": 99, "overlap": 49}, True),
        ({"primary": "sentence_window", "window_size": 4, "window_overlap": 3}, False),
    ],
)
def test_the_chunker_follows_the_chunking_rule(config: dict[str, Any], accepted: bool) -> None:
    values = dict(config)
    method = values.pop("primary", "recursive")
    assert _accepts(ChunkConfig, {"method": method, **values}) is accepted
    assert _accepts(ChunkerConfig, config) is accepted
    if accepted:
        assert ChunkerConfig(**config).to_chunk_config() == ChunkConfig(method=method, **values)


def test_filters_are_the_query_filters_without_documents() -> None:
    assert set(FiltersConfig.model_fields) == set(QueryFilters.model_fields) - {"document_ids"}


def test_messages_do_not_repeat_config_values() -> None:
    secret = "zz-secret-zz"
    nodes, edges = linear()
    nodes[0]["config"] = {"mode": "documents", "document_ids": [secret]}
    nodes[1]["config"] = {"primary": secret}
    nodes[2]["config"] = {"model": secret}
    nodes[4]["config"] = {"children": [secret], "augmentation": secret}
    nodes[5]["config"] = {"parameters": {"k1": secret}}
    nodes[6]["config"] = {"temperature": secret}
    report = check(nodes, edges)
    assert len(report.errors) >= 6
    assert not [i for i in report.errors if secret in i.message]


# --- techniques and models ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "technique", "code", "hint"),
    [
        ("retriever", "self_query", "technique_unavailable", "Deferred"),
        ("retriever", "dense", "unknown_technique", "use 'semantic'"),
        ("retriever", "bm25_boost", "unknown_technique", "retrieval:hybrid"),
        ("chunker", "parent_child", "unknown_technique", "retrieval:parent_document"),
        ("chunker", "agentic", "unknown_technique", "not a known chunking technique"),
        ("reranker", "mmr_diversity", "unknown_technique", "use 'diversity'"),
        ("reranker", "cohere", "technique_unavailable", "not built"),
    ],
)
def test_primary_technique_must_be_a_runnable_registry_id(
    kind: str, technique: str, code: str, hint: str
) -> None:
    report = check_config(kind, primary=technique)
    assert found(report) == [(code, f"{kind}-1", "primary")]
    assert hint in report.errors[0].message


def test_cross_encoder_without_the_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("retrivex.rerank.registry.sentence_transformers_installed", lambda: False)
    report = check_config("reranker", primary="cross_encoder")
    assert codes(report) == ["technique_unavailable"]
    assert "`local` extra" in report.errors[0].message


def test_an_enabled_alternative_only_warns() -> None:
    report = check_config(
        "retriever",
        techniques=[{"id": "hybrid"}, {"id": "self_query"}, {"id": "mmr", "enabled": False}],
    )
    assert (report.valid, report.health) == (True, "yellow")
    assert [(w.code, w.field) for w in report.warnings] == [("technique_not_run", "techniques.1")]
    report = check_config("retriever", techniques=[{"id": "hybrid"}, {"id": "dense"}])
    assert found(report) == [("unknown_technique", "retriever-1", "techniques.1.id")]


def test_augmentation_base_method_and_ensemble_children() -> None:
    report = check_config("retriever", primary="hyde", augmentation="multi_query")
    assert found(report) == [("invalid_parameters", "retriever-1", "augmentation")]
    assert check_config("retriever", primary="hyde", augmentation="hyde").valid
    assert check_config("retriever", primary="ensemble", children=["semantic", "mmr"]).valid
    report = check_config("retriever", primary="ensemble", children=["hyde"])
    assert found(report) == [("invalid_parameters", "retriever-1", "children")]
    report = check_config("retriever", primary="ensemble", children=["vector"])
    assert found(report) == [("unknown_technique", "retriever-1", "children.0")]
    report = check_config("chunker", primary="contextual", base_method="contextual")
    assert found(report) == [("invalid_parameters", "chunker-1", "base_method")]
    report = check_config("chunker", primary="contextual", base_method="nope")
    assert found(report) == [("unknown_technique", "chunker-1", "base_method")]


@pytest.mark.parametrize(
    ("config", "where"),
    [({"parameters": {"nope": 1}}, "parameters"), ({"model": "some-model"}, "model")],
)
def test_reranker_parameters_and_model(config: dict[str, Any], where: str) -> None:
    report = check_config("reranker", **config)
    assert found(report) == [("invalid_parameters", "reranker-1", where)]


def test_hosted_embedding_needs_a_key_and_the_allowlist() -> None:
    model = "text-embedding-3-small"
    assert codes(check_config("embedder", model=model)) == ["model_unavailable"]
    keyed = make_settings(OPENAI_API_KEY="sk-test")
    assert codes(check_config("embedder", keyed, model=model)) == ["model_not_allowed"]
    large = "text-embedding-3-large"
    listed = make_settings(OPENAI_API_KEY="sk-test", allowed_embedding_models=[model, large])
    assert check_config("embedder", listed, model=model).health == "green"
    report = check_config("embedder", listed, model=large)
    assert report.valid and [w.code for w in report.warnings] == ["exact_scan"]
    assert codes(check_config("embedder", model="voyage-code-3")) == ["model_unavailable"]
    assert codes(check_config("embedder", model="nope")) == ["unknown_model"]
    assert INDEXED_DIMENSIONS == chunk_model.INDEXED_DIMENSIONS


def test_language_model_needs_a_provider_and_the_allowlist() -> None:
    unconfigured = make_settings(llm_provider="openai_compat")
    report = check_config("generator", unconfigured)
    assert found(report) == [("model_unavailable", "generator-1", "model")]
    real = make_settings(
        llm_provider="auto", llm_base_url="http://llm.invalid/v1", allowed_llm_models=["small"]
    )
    assert codes(check_config("generator", real, model="huge")) == ["model_not_allowed"]
    assert check_config("generator", real, model="small").valid
    report = check_config("reranker", real, primary="llm_pointwise", model="huge")
    assert found(report) == [("model_not_allowed", "reranker-1", "model")]


# --- cost --------------------------------------------------------------------------------------

EMBEDDER = {"model": "text-embedding-3-small"}
GENERATOR = {"model": "gpt-4o-mini"}


def priced(**configs: Any) -> dict[str, Any]:
    """The `estimated_cost` of a linear graph with a priced embedder and language model."""
    graph = linear_graph(**{"embedder": EMBEDDER, "generator": GENERATOR, **configs})
    cost = validate_graph(graph, VOCAB, SETTINGS, Volume(1_000_000, 1_000)).estimated_cost
    assert cost["status"] == "ok"
    return cost


def test_cost_is_the_estimate_of_the_flat_graph() -> None:
    graph = linear_graph(
        chunker={"primary": "contextual", "chunk_size": 400, "overlap": 40},
        embedder=EMBEDDER,
        retriever={"primary": "hyde"},
        generator={"model": "gpt-4o"},
    )
    retriever = {"top_k": 5, "avg_chunk_tokens": 100, "augmentation": ["hyde"]}
    flat = {
        "nodes": [
            node("chunker-1", "chunker", chunk_size=400, overlap=40, contextual=True),
            node("embedder-1", "embedder", model="text-embedding-3-small"),
            node("retriever-1", "retriever", **retriever),
            node("reranker-1", "reranker", primary="bm25"),
            node("generator-1", "generator", model="gpt-4o"),
        ]
    }
    volume = Volume(1_000_000, 5_000)
    expected = pipeline_graph_cost(flat, volume, utility_model="fake")  # offline server
    assert expected.ingestion is not None and expected.query is not None
    cost = validate_graph(graph, VOCAB, SETTINGS, volume).estimated_cost
    assert cost == {
        "status": "ok",
        "currency": "USD",
        "ingestion": expected.ingestion.total_ingestion_cost,
        "per_query": expected.query.per_query_cost,
        "monthly_queries": expected.monthly_query_cost,
        "total": expected.estimated_cost,
        "queries_per_month": 5_000,
        "doc_char_count": 1_000_000,
        "prices_as_of": "2026-12-01",
        "prices_verified": False,
        "notes": [],
        "per_query_breakdown": expected.query.breakdown,
        "ingestion_breakdown": {
            "embedding": expected.ingestion.embedding_cost,
            "contextual_chunking": expected.ingestion.contextual_chunking_cost,
        },
    }
    assert cost["total"] > 0
    assert sum(cost["per_query_breakdown"].values()) == pytest.approx(cost["per_query"])
    assert sum(cost["ingestion_breakdown"].values()) == pytest.approx(cost["ingestion"])


def test_contextual_chunking_costs_more() -> None:
    plain = priced()
    contextual = priced(chunker={"primary": "contextual"})
    assert contextual["ingestion"] > plain["ingestion"]
    assert contextual["total"] > plain["total"]


@pytest.mark.parametrize(
    "retriever",
    [
        {"primary": "hyde"},
        {"primary": "multi_query"},
        {"primary": "query_expansion"},
        {"augmentation": "hyde"},
        {"augmentation": "multi_query"},
        {"augmentation": "expansion"},
    ],
)
def test_augmented_retrieval_costs_more(retriever: dict[str, str]) -> None:
    view = cost_view(linear_graph(embedder=EMBEDDER, retriever=retriever), SETTINGS)
    estimated = pipeline_graph_cost(view, Volume(1_000)).query
    assert estimated is not None
    names = estimated.augmentation
    assert len(names) == 1 and names[0] in AUGMENTATION_TOKENS
    plain, augmented = priced(), priced(retriever=retriever)
    assert augmented["per_query"] > plain["per_query"]
    assert augmented["total"] > plain["total"]


def test_every_augmented_strategy_has_a_price() -> None:
    assert set(AUGMENTED_STRATEGIES.values()) == set(AUGMENTATION_TOKENS)


def test_cost_view_prices_the_passages_that_reach_the_prompt() -> None:
    def passages(**configs: Any) -> tuple[int, int]:
        view = cost_view(linear_graph(**configs), SETTINGS)
        estimated = pipeline_graph_cost(view, Volume(1_000)).query
        assert estimated is not None
        return estimated.top_k, estimated.avg_chunk_tokens

    assert passages() == (5, 128)  # the reranker keeps 5 of 20; chunks of 512 characters
    assert passages(reranker=False) == (5, 128)
    assert passages(reranker={"top_n": 30, "top_k": 8}, generator={"context_chunks": 20})[0] == 8
    no_reranker = {"reranker": False, "retriever": {"top_k": 40}}
    assert passages(**no_reranker, generator={"context_chunks": 3})[0] == 3
    assert passages(chunker={"chunk_size": 2000})[1] == 150  # cut to 600 characters
    assert passages(generator={"context_chars": 50})[1] == 12


def test_cost_view_and_the_estimator_agree() -> None:
    # covers: F-CST-05; a linear pipeline costs what /cost/compare says for the same settings
    retriever = {"primary": "hybrid", "augmentation": "hyde", "top_k": 5}
    chunker = {"primary": "contextual", "chunk_size": 400, "overlap": 40}
    generator = {"model": "gpt-4o", "context_chunks": 5, "context_chars": 4000}
    pipeline = linear_graph(
        chunker=chunker,
        embedder=EMBEDDER,
        retriever=retriever,
        reranker=False,
        generator=generator,
    )
    cost = pipeline_graph_cost(
        cost_view(pipeline, SETTINGS), Volume(500_000, 2_000), utility_model="gpt-4o-mini"
    )
    [flat] = compare(
        500_000,
        [
            {
                "chunk_size": 400,
                "overlap": 40,
                "embedding_model": EMBEDDER["model"],
                "llm_model": "gpt-4o",
                "contextual_chunking": True,
                "top_k": 5,
                "avg_chunk_tokens": 100,
                "augmentation": ["hyde"],
                "queries_per_month": 2_000,
            }
        ],
        utility_model="gpt-4o-mini",
    )
    assert cost.ingestion == flat.ingestion and cost.query == flat.query


def test_retriever_top_k_behind_a_reranker_does_not_change_the_cost() -> None:
    assert priced(retriever={"top_k": 10}) == priced(retriever={"top_k": 50})
    assert priced(reranker=False, retriever={"top_k": 1})["total"] < priced()["total"]


def test_cost_view_models_default_to_what_the_server_runs() -> None:
    def models(settings: Settings, **configs: Any) -> list[str]:
        view = cost_view(linear_graph(**configs), settings)
        return [n["config"]["model"] for n in view["nodes"] if "model" in n["config"]]

    assert models(SETTINGS) == ["retrivex-hash-384", "fake"]
    real = make_settings(llm_provider="auto", llm_base_url="http://llm.invalid/v1")
    assert models(real, embedder={"model": "embed-v4"}) == ["embed-v4.0", "gpt-4o-mini"]


def test_an_unpriced_model_warns_and_has_no_amounts() -> None:
    report = check_config("generator", model="local-llama")
    assert (report.valid, report.health) == (True, "yellow")
    assert [(w.code, w.node_id) for w in report.warnings] == [("cost_unpriced", "generator-1")]
    assert "local-llama" not in report.warnings[0].message
    cost = report.estimated_cost
    assert cost["status"] == "unpriced"
    assert [cost[k] for k in ("ingestion", "per_query", "monthly_queries", "total")] == [None] * 4


def test_report_has_the_contract_shape() -> None:
    out = check([], []).as_dict()
    assert set(out) == {"valid", "health", "errors", "warnings", "estimated_cost"}
    assert (out["valid"], out["health"]) == (False, "red")
    assert set(out["errors"][0]) == {"code", "message", "node_id", "edge", "field"}
