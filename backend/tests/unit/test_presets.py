"""The builtin preset files, the graph each one describes and what may be said about them.

covers: F-PRE-01, F-PRE-04, F-PRE-05
"""

import json
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from retrivex.config import Settings
from retrivex.cost.estimate import Volume
from retrivex.pipeline.validate import validate_graph
from retrivex.presets import service
from retrivex.presets.graph import (
    BuiltinPreset,
    PresetConfiguration,
    to_graph,
    with_recommended,
)
from retrivex.recommend import vocabulary
from retrivex.rerank import registry as rerank_registry

ROOT = Path(__file__).resolve().parents[3]
PRESETS = {p.builtin_key: p for p in service.load_builtins()[0]}
NODE_ORDER = ["source", "chunker", "embedder", "vector_store", "retriever", "generator"]
SIZE_CONTROLLED = {"recursive", "code_aware", "heading_based", "paragraph", "semantic"}
SMALL, LARGE = "text-embedding-3-small", "text-embedding-3-large"

# key: name, category, chunker (method, size, overlap), retriever values that differ from the
# defaults, generator (temperature, max_tokens, context_chunks, context_chars)
CONFIGURATIONS: dict[str, tuple[Any, ...]] = {
    "balanced-qa": (
        "General Purpose QA",
        "qa",
        ("recursive", 1000, 200),
        {"primary": "hybrid", "alpha": 0.7, "top_k": 5},
        (0.7, 800, 5, 1000),
    ),
    "semantic-search": (
        "Semantic Search Engine",
        "search",
        ("recursive", 500, 50),
        {"primary": "semantic", "top_k": 20},
        (0.0, 256, 5, 500),
    ),
    "document-summarization": (
        "Document Summarization",
        "analysis",
        ("recursive", 3000, 200),
        {"primary": "mmr", "mmr_lambda": 0.5, "fetch_k": 30, "top_k": 10},
        (0.3, 4000, 10, 3000),
    ),
    "chatbot-memory": (
        "Chatbot with Memory",
        "chatbot",
        ("sentence_window", 512, 50),
        {"primary": "hybrid", "alpha": 0.7, "top_k": 4},
        (0.8, 500, 4, 1000),
    ),
    "code-documentation": (
        "Code Documentation Search",
        "search",
        ("code_aware", 1500, 0),
        {"primary": "hybrid", "alpha": 0.4, "top_k": 8},
        (0.2, 2000, 8, 1500),
    ),
    "customer-support": (
        "Customer Support Bot",
        "chatbot",
        ("recursive", 500, 50),
        {"primary": "hybrid", "alpha": 0.7, "top_k": 3, "augmentation": "expansion"},
        (0.5, 300, 3, 500),
    ),
    "financial-report": (
        "Financial Report Analysis",
        "analysis",
        ("heading_based", 1500, 200),
        {"primary": "hybrid", "alpha": 0.5, "top_k": 8},
        (0.1, 1500, 8, 1500),
    ),
    "academic-research": (
        "Academic Research Analysis",
        "analysis",
        ("paragraph", 800, 100),
        {"primary": "parent_document", "parent_size": 2000, "top_k": 6},
        (0.3, 2000, 6, 2000),
    ),
    "legal-document-qa": (
        "Legal Document QA",
        "qa",
        ("paragraph", 1200, 200),
        {
            "primary": "hybrid",
            "alpha": 0.7,
            "top_k": 5,
            "augmentation": "multi_query",
            "variants": 3,
        },
        (0.1, 1000, 5, 1200),
    ),
    "medical-records-qa": (
        "Medical Records QA",
        "qa",
        ("semantic", 1000, 0),
        {
            "primary": "hybrid",
            "alpha": 0.6,
            "top_k": 7,
            "augmentation": "multi_query",
            "variants": 3,
        },
        (0.0, 1500, 7, 1000),
    ),
}
# key: recommended embedder, reranker (top_n, top_k), LLM; expected accuracy, ms, USD per 1000
RECOMMENDED: dict[str, tuple[Any, ...]] = {
    "balanced-qa": (SMALL, None, "gpt-4o-mini", (0.82, 0.90, 1000, 0.04)),
    "semantic-search": (SMALL, None, "gpt-4o-mini", (0.80, 0.88, 300, 0.015)),
    "document-summarization": (SMALL, None, "gpt-4o-mini", (0.85, 0.92, 8000, 0.40)),
    "chatbot-memory": (SMALL, None, "gpt-4o-mini", (0.85, 0.92, 800, 0.05)),
    "code-documentation": (SMALL, (20, 5), "gpt-4o", (0.88, 0.95, 1200, 0.12)),
    "customer-support": (SMALL, None, "gpt-4o-mini", (0.80, 0.88, 600, 0.02)),
    "financial-report": (LARGE, (50, 8), "gpt-4o", (0.88, 0.94, 2000, 0.12)),
    "academic-research": ("embed-english-v3.0", (20, 6), "gpt-4o", (0.85, 0.93, 3000, 0.10)),
    "legal-document-qa": (LARGE, (20, 5), "gpt-4o", (0.85, 0.92, 1500, 0.08)),
    "medical-records-qa": (LARGE, (30, 5), "gpt-4o", (0.90, 0.96, 2500, 0.15)),
}
# What the product spec or the preset's name promises and this build does not do, by the words
# its limitations must use.
LIMITATIONS: dict[str, list[str]] = {
    "balanced-qa": ["vector similarity search", "gpt-3.5-turbo"],
    "semantic-search": ["Not retrieval only", "shared words, not meaning"],
    "document-summarization": ["No map-reduce", "similarity search", "gpt-3.5-turbo-16k"],
    "chatbot-memory": ["No memory", "1000 characters"],
    "code-documentation": ["voyage-code-2", "Cohere rerank", "were not measured"],
    "customer-support": ["No score threshold", "No chat history", "gpt-3.5-turbo"],
    "financial-report": ["Cohere rerank", "names 10"],
    "academic-research": ["No map-reduce", "parent 2000 / child 400", "Cohere rerank"],
    "legal-document-qa": ["No score threshold", "metadata", "Cohere rerank"],
    "medical-records-qa": ["HyDE", "0.60 threshold", "150 character overlap", "Cohere rerank"],
}


def settings(**values: Any) -> Settings:
    return Settings(_env_file=None, **values)


def test_ten_presets_with_unique_keys_and_names() -> None:
    presets, failed = service.load_builtins()
    assert failed == [] and len(presets) == 10
    assert {p.builtin_key for p in presets} == set(CONFIGURATIONS)
    assert len({p.name for p in presets}) == 10
    categories = [p.category for p in presets]
    assert {c: categories.count(c) for c in set(categories)} == {
        "qa": 3,
        "search": 2,
        "analysis": 3,
        "chatbot": 2,
    }
    assert service.DEFAULT_KEY in PRESETS


@pytest.mark.parametrize("key", sorted(CONFIGURATIONS))
def test_the_configuration_is_the_planned_one(key: str) -> None:
    name, category, chunker, retriever, generator = CONFIGURATIONS[key]
    preset = PRESETS[key]
    config = preset.configuration
    assert (preset.name, preset.category) == (name, category)
    assert (config.chunker.primary, config.chunker.chunk_size, config.chunker.overlap) == chunker
    got = config.retriever.model_dump()
    assert {k: got[k] for k in retriever} == retriever
    assert config.retriever.augmentation == retriever.get("augmentation")
    g = config.generator
    assert (g.temperature, g.max_tokens, g.context_chunks, g.context_chars) == generator
    assert g.model is None and g.system_prompt is None
    assert config.embedder.model is None


def test_the_options_of_single_chunkers() -> None:
    window = PRESETS["chatbot-memory"].configuration.chunker
    assert (window.window_size, window.window_overlap) == (3, 1)
    semantic = PRESETS["medical-records-qa"].configuration.chunker
    assert (semantic.threshold_percentile, semantic.min_chunk_size, semantic.window_size) == (
        90,
        100,
        1,
    )


@pytest.mark.parametrize("key", sorted(RECOMMENDED))
def test_recommended_models_and_expected_metrics(key: str) -> None:
    embedder, rerank, llm, (low, high, ms, usd) = RECOMMENDED[key]
    preset = PRESETS[key]
    rec = preset.recommended
    assert (rec.embedding_model, rec.llm_model) == (embedder, llm)
    if rerank is None:
        assert rec.reranker is None
    else:
        assert rec.reranker is not None and rec.reranker.primary == "cross_encoder"
        assert (rec.reranker.top_n, rec.reranker.top_k) == rerank
    m = preset.expected_metrics
    assert (m.accuracy_min, m.accuracy_max, m.latency_ms, m.cost_per_1000_queries_usd) == (
        low,
        high,
        ms,
        usd,
    )
    assert m.measured is False and "not measured" in m.source


@pytest.mark.parametrize("key", sorted(CONFIGURATIONS))
def test_the_graph_runs_offline(key: str) -> None:
    offline = settings()
    graph = to_graph(PRESETS[key].configuration, ref=key)
    report = validate_graph(graph, vocabulary.build(offline), offline, Volume(0))
    assert report.errors == [] and report.warnings == []
    assert graph.settings.origin is not None
    assert (graph.settings.origin.kind, graph.settings.origin.ref) == ("preset", key)


@pytest.mark.parametrize("key", sorted(CONFIGURATIONS))
def test_sizes_fit_and_no_word_based_reranker(key: str) -> None:
    preset = PRESETS[key]
    config = preset.configuration
    if config.chunker.primary in SIZE_CONTROLLED:
        assert config.generator.context_chars >= config.chunker.chunk_size
    assert config.retriever.top_k is not None
    assert config.generator.context_chunks <= config.retriever.top_k
    assert config.reranker is None
    text = json.dumps(preset.recommended.model_dump(mode="json")) + json.dumps(
        preset.configuration.model_dump(mode="json")
    )
    for method in ("bm25", "flashrank", "cascade", "contextual"):
        assert f'"{method}"' not in text


def test_six_nodes_without_a_reranker_with_edge_ids() -> None:
    graph = to_graph(PRESETS["customer-support"].configuration, ref="x")
    assert [n.type for n in graph.nodes] == NODE_ORDER
    assert [(e.id, e.source, e.target) for e in graph.edges] == [
        (f"e_{a.id}_{b.id}", a.id, b.id) for a, b in pairwise(graph.nodes)
    ]
    retriever = graph.nodes[4]
    assert retriever.type == "retriever" and retriever.config.augmentation == "expansion"


@pytest.mark.parametrize("key", sorted(RECOMMENDED))
def test_with_recommended_returns_a_copy(key: str) -> None:
    preset = PRESETS[key]
    before = preset.configuration.model_dump()
    out = with_recommended(preset.configuration, preset.recommended)
    assert preset.configuration.model_dump() == before
    assert out.embedder.model == preset.recommended.embedding_model
    assert out.generator == preset.configuration.generator  # the LLM is never applied
    graph = to_graph(out, ref=key)
    rerank = preset.recommended.reranker
    if rerank is None:
        assert [n.type for n in graph.nodes] == NODE_ORDER
        assert out.retriever.top_k == preset.configuration.retriever.top_k
    else:
        assert [n.type for n in graph.nodes] == [*NODE_ORDER[:5], "reranker", "generator"]
        assert out.retriever.top_k == rerank.top_n
        assert graph.edges[4].id == "e_retriever-1_reranker-1"


def view(key: str, **values: Any) -> dict[str, Any]:
    rec = PRESETS[key].recommended.model_dump(mode="json")
    return service.recommended_view(rec, settings(**values))


def test_a_keyless_server_shows_recommended_models_as_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rerank_registry, "sentence_transformers_installed", lambda: False)
    for key, preset in PRESETS.items():
        out = view(key)
        embedding = out["embedding_model"]
        assert embedding["available"] is False and "API_KEY is not set" in embedding["reason"]
        assert out["llm_model"]["available"] is False and "fake" in out["llm_model"]["reason"]
        if preset.recommended.reranker is None:
            assert out["reranker"] is None
        else:
            assert out["reranker"]["available"] is False
            assert "local" in out["reranker"]["reason"]


def test_availability_needs_the_key_and_the_allow_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rerank_registry, "sentence_transformers_installed", lambda: True)
    keyed = view("legal-document-qa", openai_api_key="k")
    assert keyed["embedding_model"]["available"] is False
    assert "RETRIVEX_ALLOWED_EMBEDDING_MODELS" in keyed["embedding_model"]["reason"]
    assert "RETRIVEX_ALLOWED_LLM_MODELS" in keyed["llm_model"]["reason"]  # gpt-4o, not listed
    assert keyed["reranker"]["available"] is True and keyed["reranker"]["reason"] is None
    enabled = view(
        "legal-document-qa",
        openai_api_key="k",
        allowed_embedding_models=LARGE,
        allowed_llm_models="gpt-4o",
    )
    for part in ("embedding_model", "llm_model"):
        assert enabled[part]["available"] is True and enabled[part]["reason"] is None


@pytest.mark.parametrize("key", sorted(LIMITATIONS))
def test_limitations_name_what_is_not_done(key: str) -> None:
    text = " ".join(PRESETS[key].limitations)
    for words in LIMITATIONS[key]:
        assert words in text


def test_medical_and_legal_descriptions_give_no_advice() -> None:
    assert "Not medical advice" in PRESETS["medical-records-qa"].description
    assert "Not legal advice" in PRESETS["legal-document-qa"].description
    assert "keeps no chat history" in PRESETS["chatbot-memory"].description


def test_the_benchmark_report_still_supports_what_the_presets_say() -> None:
    """If this fails after the report was regenerated, check the presets' wording against it."""
    report = (ROOT / "docs" / "benchmark-report.md").read_text(encoding="utf-8")
    section = report.split("## What explained the recommender's result before R4")[1]
    section = section.split("## What was wrong")[0]
    tables = section.split("### `")[1:]
    assert len(tables) == 2
    for table in tables:
        rows = [line.split("|") for line in table.splitlines() if line.startswith("| ")]
        mrr = {r[1].strip(): (float(r[2]), float(r[3])) for r in rows[1:]}
        hybrid, semantic = mrr["hybrid(a=0.7)"], mrr["semantic"]
        assert hybrid[0] > semantic[0] > mrr["mmr(lambda=0.5)"][0]
        if "bge" in table.splitlines()[0]:  # why no preset adds a BM25 reranker
            assert hybrid[1] < hybrid[0] and semantic[1] < semantic[0]
    assert "| code | code_aware 400/0, hybrid, none |" in report
    assert "**No cross-encoder** was run" in report


def test_an_unknown_option_or_a_missing_part_is_refused() -> None:
    data = PRESETS["balanced-qa"].configuration.model_dump(mode="json")
    data["retriever"]["score_threshold"] = 0.7
    with pytest.raises(ValidationError, match="score_threshold"):
        PresetConfiguration.model_validate(data)
    for part in ("chunker", "embedder", "retriever", "generator"):
        partial = PRESETS["balanced-qa"].configuration.model_dump(mode="json")
        del partial[part]
        with pytest.raises(ValidationError, match=part):
            PresetConfiguration.model_validate(partial)


def test_a_bad_file_is_skipped_and_the_others_load(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for preset in PRESETS.values():
        data = preset.model_dump(mode="json")
        (tmp_path / f"{preset.builtin_key}.json").write_text(json.dumps(data))
    (tmp_path / "balanced-qa.json").write_text('{"builtin_key": "balanced-qa", ')
    misnamed = PRESETS["semantic-search"].model_dump(mode="json")
    (tmp_path / "zz-copy.json").write_text(json.dumps(misnamed))
    monkeypatch.setattr(service, "builtin_dir", lambda: tmp_path)
    presets, failed = service.load_builtins()
    assert failed == ["balanced-qa.json", "zz-copy.json"]
    assert sorted(p.builtin_key for p in presets) == sorted(set(PRESETS) - {"balanced-qa"})
    assert all(isinstance(p, BuiltinPreset) for p in presets)
