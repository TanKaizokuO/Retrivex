"""The strategy guide: catalogue, search, pairs and decision trees.

covers: F-GDE-01, F-GDE-02, F-GDE-03, F-GDE-04, F-UI-26
"""

import itertools
from collections import Counter
from dataclasses import replace

import pytest
from pydantic import ValidationError

from retrivex.chunking.base import ChunkConfig
from retrivex.config import Settings
from retrivex.guide import service
from retrivex.recommend import stages, vocabulary
from retrivex.rerank import registry as rerank_registry
from retrivex.schemas.query import QueryRequest, RerankSpec

VOCAB = vocabulary.build(Settings(_env_file=None, llm_provider="fake"))
GUIDE = service.Guide(VOCAB)
DATA = service.load()
ENTRIES = DATA.catalogue.entries


def test_catalogue_has_8_chunking_18_retrieval_and_13_reranking_entries() -> None:
    assert Counter(e.category for e in ENTRIES) == {
        "chunking": 8,
        "retrieval": 18,
        "reranking": 13,
    }
    assert len({(e.category, e.id) for e in ENTRIES}) == 39


def test_retrieval_entries_are_the_registry_guide_set() -> None:
    expected = {t.id for t in VOCAB.stage("retrieval") if t.extra.get("in_guide")}
    assert {e.id for e in ENTRIES if e.category == "retrieval"} == expected


def test_reranking_entries_are_the_rerank_registry() -> None:
    expected = {m["name"] for m in rerank_registry.list_methods()}
    assert {e.id for e in ENTRIES if e.category == "reranking"} == expected


@pytest.mark.parametrize("category", service.CATEGORIES)
def test_every_vocabulary_id_and_alias_has_a_guide_entry(category: str) -> None:
    for technique in VOCAB.stage(category):  # type: ignore[arg-type]
        for ref in (technique.id, *technique.aliases):
            entry = GUIDE.get(ref, category)
            assert entry is not None, ref
            assert (entry.category, entry.id) == (category, technique.id)
            assert entry.available == technique.available
            assert entry.unavailable_reason == technique.reason


def test_supplementary_entries_are_vocabulary_ids_outside_the_39() -> None:
    for entry in DATA.catalogue.supplementary:
        assert VOCAB.get(entry.category, entry.id) is not None, entry.id
        assert GUIDE.get(entry.id, entry.category).in_catalogue is False  # type: ignore[union-attr]
        assert entry.id not in {e.id for e in ENTRIES if e.category == entry.category}


def test_no_reranker_has_an_entry_and_is_where_the_tree_starts() -> None:
    entry = GUIDE.get("none", "reranking")
    assert entry is not None and entry.available and not entry.in_catalogue
    tree = DATA.trees["reranking"]
    assert tree.question == "Is a neural embedding model in use?"
    yes, no = tree.options
    assert isinstance(yes.next, service.Leaf) and yes.next.leaf == "none"
    assert "none" not in {leaf.leaf for leaf in service.leaves(no.next)}


def test_unavailable_entries_say_why() -> None:
    for entry in GUIDE.search():
        assert entry.available == (entry.unavailable_reason is None), entry.id
    deferred = GUIDE.get("self_query")
    assert deferred is not None
    assert not deferred.available


def test_llm_and_gpu_flags() -> None:
    # The spec's twelve, plus the two that call the model in this build.
    assert {e.id for e in ENTRIES if e.requires_llm} == {
        "contextual",
        "multi_query",
        "hyde",
        "query_expansion",
        "contextual_compression",
        "self_query",
        "sub_query",
        "step_back",
        "adaptive",
        "corrective",
        "llm_pointwise",
        "llm_listwise",
        "llm_pairwise",
        "cascade",
    }
    assert [e.category for e in ENTRIES if e.id == "contextual" and e.requires_llm] == ["chunking"]
    assert not any(e.requires_gpu for e in DATA.catalogue.all())


def test_requires_llm_matches_the_vocabulary() -> None:
    for entry in GUIDE.search():
        if entry.available:
            technique = VOCAB.get(entry.category, entry.id)
            assert technique is not None
            assert entry.requires_llm == technique.needs_llm, (entry.category, entry.id)


def test_the_guide_does_not_advise_a_lexical_rerank_after_a_neural_embedder() -> None:
    lexical = {"bm25", "flashrank"}
    for entry in DATA.catalogue.all():
        if entry.category == "retrieval":
            assert lexical.isdisjoint(entry.pairs_with), entry.id
    for ref in sorted(lexical):
        reranker = GUIDE.get(ref, "reranking")
        assert reranker is not None
        assert any("neural" in line for line in reranker.avoid_when), ref
    for ref in ("lost_in_middle", "contextual"):
        example = GUIDE.get(ref, "reranking")
        assert example is not None
        assert not any(name in str(example.example_config) for name in lexical), ref


def test_shared_ids_and_spec_names() -> None:
    def key(ref: str, category: str | None = None) -> tuple[str, str]:
        entry = GUIDE.get(ref, category)
        assert entry is not None
        return entry.category, entry.id

    assert key("sentence_window") == ("chunking", "sentence_window")
    assert key("sentence_window", "retrieval") == ("retrieval", "sentence_window")
    assert key("sentence_window_retrieval") == ("retrieval", "sentence_window")
    assert key("contextual_rerank") == ("reranking", "contextual")
    assert key("dense") == ("retrieval", "semantic")
    assert key("Cross-Encoder") == ("reranking", "cross_encoder")
    assert GUIDE.get("nope") is None
    assert GUIDE.get("hybrid", "chunking") is None


def test_pairs_resolve() -> None:
    for entry in DATA.catalogue.all():
        found = GUIDE.pairs(entry.id, entry.category)
        assert found is not None
        assert len(found) == len(entry.pairs_with), entry.id
    hyde = GUIDE.pairs("hyde")
    assert hyde is not None
    assert (hyde[0].category, hyde[0].id) == ("retrieval", "semantic")
    assert GUIDE.pairs("nope") is None


def test_bad_data_is_rejected() -> None:
    entry = ENTRIES[0].model_dump()
    with pytest.raises(ValidationError, match="unknown ids"):
        service.Catalogue(entries=[{**entry, "pairs_with": ["nope"]}], supplementary=[])
    with pytest.raises(ValidationError):
        service.Strategy.model_validate({**entry, "accuracy_tier": "state-of-the-art"})
    with pytest.raises(ValidationError, match="used twice"):
        service.Catalogue(entries=[{**entry, "pairs_with": []}] * 2, supplementary=[])


def test_search_table_finds_the_entries_about_tables() -> None:
    found = {(e.category, e.id) for e in GUIDE.search(q="TABLE")}
    assert {
        ("chunking", "fixed"),
        ("chunking", "paragraph"),
        ("retrieval", "hybrid"),
        ("retrieval", "keyword"),
        ("retrieval", "sentence_window"),
    } <= found
    assert ("reranking", "cohere") not in found


def test_search_covers_name_summary_and_guidance() -> None:
    assert "cross_encoder" in {e.id for e in GUIDE.search(q="cross-encoder")}  # name
    assert "fixed" in {e.id for e in GUIDE.search(q="set number of characters")}  # summary
    assert "hyde" in {e.id for e in GUIDE.search(q="imagined answer")}  # guidance
    assert "code_aware" in {e.id for e in GUIDE.search(q="repositories")}  # best_for
    assert GUIDE.search(q="zebra") == []
    assert len(GUIDE.search(q="  ")) == 39


def test_filters_combine() -> None:
    found = GUIDE.search(category="reranking", q="rank", cost="free", requires_llm=False)
    assert found
    assert all(e.category == "reranking" and e.cost == "free" and not e.requires_llm for e in found)
    assert "cohere" not in {e.id for e in found}
    assert len(GUIDE.search(requires_gpu=False)) == 39
    assert GUIDE.search(requires_gpu=True) == []
    slow = GUIDE.search(complexity="advanced", latency="slow", accuracy_tier="state-of-art")
    assert {e.id for e in slow} == {"contextual", "corrective", "llm_listwise", "llm_pairwise"}


def test_example_configs_are_accepted_by_the_real_schemas() -> None:
    for entry in DATA.catalogue.all():
        config = dict(entry.example_config)
        if entry.category == "chunking":
            ChunkConfig(**config)
        elif entry.category == "retrieval":
            QueryRequest(query="example", **config)
        elif entry.id == "none":
            assert config == {}  # not a method: a request leaves the rerank block out
        else:
            spec = RerankSpec(**config)
            rerank_registry.get_info(spec.method).params.model_validate(spec.parameters)


@pytest.mark.parametrize("category", service.CATEGORIES)
def test_every_tree_leaf_is_a_vocabulary_id_with_an_entry(category: str) -> None:
    for leaf in service.leaves(DATA.trees[category]):
        technique = VOCAB.get(category, leaf.leaf)  # type: ignore[arg-type]
        assert technique is not None and technique.id == leaf.leaf, leaf.leaf
        assert GUIDE.get(leaf.leaf, category) is not None


def _named(result: stages.StageResult) -> set[str]:
    """Every technique the engine's rules named for a stage, runnable or not."""
    named = {*result.chosen_ids(), *(s.id for s in result.skipped)}
    return named | ({result.primary.fallback_from} - {None})  # type: ignore[operator]


def _requirement_inputs() -> list[stages.Inputs]:
    grid = itertools.product(
        ("general", "code", "legal", "academic"),
        ("small", "large"),
        ("accuracy", "speed", "cost"),
        ("free", "moderate", "unlimited"),
        ("factoid", "multi-hop", "analytical", "conversational"),
        (False, True),
    )
    return [
        stages.Inputs(
            doc_type=d,
            corpus_size=c,
            priority=p,
            budget=b,
            query_type=q,
            has_metadata=m,
            has_gpu=m,
        )
        for d, c, p, b, q, m in grid
    ]


def _profile_inputs() -> list[stages.Inputs]:
    base = {"total_words": 1000.0, "avg_sentence_length": 18.0, "avg_paragraph_sentences": 4.0}
    variants: list[dict[str, float]] = [
        {},
        {"code_ratio": 0.5},
        {"heading_depth": 3},
        {"question_density": 0.1},
        {"avg_sentence_length": 30},
        {"avg_sentence_length": 10, "avg_paragraph_sentences": 2},
        {"heading_density": 0.05},
        {"vocabulary_diversity": 0.9},
        {"total_words": 90_000},
    ]
    return [
        stages.Inputs(doc_type=d, corpus_size="small", signals={**base, **extra})
        for d in ("general", "support", "academic")
        for extra in variants
    ]


@pytest.mark.parametrize("category", service.CATEGORIES)
def test_every_tree_leaf_is_reachable_by_the_engine(category: str) -> None:
    select = stages.STAGE_FUNCTIONS[category]
    named: set[str] = set()
    inputs_list = [*_requirement_inputs(), *_profile_inputs()]
    for inputs in (*inputs_list, *(replace(i, real_embedder=True) for i in inputs_list)):
        named |= _named(select(inputs, VOCAB))
    assert {leaf.leaf for leaf in service.leaves(DATA.trees[category])} <= named


def test_unavailable_tree_leaves_name_an_alternative() -> None:
    unavailable = []
    for category in service.CATEGORIES:
        for leaf in service.leaves(DATA.trees[category]):
            technique = VOCAB.get(category, leaf.leaf)
            assert technique is not None
            if not technique.available:
                unavailable.append(leaf.leaf)
                reason = leaf.reason.lower()
                assert "use" in reason.split() or "skip" in reason.split(), leaf.leaf
    assert "sub_query" in unavailable


def test_tree_leaves_report_availability() -> None:
    tree = GUIDE.tree("retrieval")
    assert tree is not None
    assert tree["options"][0]["next"] == {
        "leaf": "semantic",
        "reason": "Plain dense search is fastest.",
        "name": "Semantic (Dense)",
        "available": True,
        "unavailable_reason": None,
    }
    assert GUIDE.tree("other") is None


# -- review A9: the chunking tree follows the R4 rules ---------------------------------------------


def test_every_chunking_leaf_can_be_the_primary() -> None:
    inputs_list = [*_requirement_inputs(), *_profile_inputs()]
    picked = {stages.select_chunking(i, VOCAB).primary.id for i in inputs_list}
    assert {leaf.leaf for leaf in service.leaves(DATA.trees["chunking"])} <= picked


def test_chunking_leaves_say_what_was_not_measured() -> None:
    for leaf in service.leaves(DATA.trees["chunking"]):
        if leaf.leaf in ("heading_based", "semantic", "contextual"):
            assert "not measured" in leaf.reason.lower(), leaf.leaf


def _chunking_leaf(*answers: str) -> str:
    node: service.Question | service.Leaf = DATA.trees["chunking"]
    for answer in answers:
        assert isinstance(node, service.Question)
        node = next(o.next for o in node.options if o.answer == answer)
    assert isinstance(node, service.Leaf)
    return node.leaf


@pytest.mark.parametrize(
    ("answers", "inputs"),
    [
        (("yes", "yes"), stages.Inputs(signals={"total_words": 900, "code_ratio": 0.5})),
        (("yes", "no"), stages.Inputs(signals={"total_words": 900, "heading_density": 0.05})),
        (("yes", "no"), stages.Inputs(doc_type="support", signals={"total_words": 900})),
        (("no", "speed"), stages.Inputs(priority="speed", doc_type="legal")),
        (("no", "accuracy, unlimited budget"), stages.Inputs(budget="unlimited", doc_type="code")),
        (("no", "neither", "legal, medical or financial"), stages.Inputs(doc_type="legal")),
        (("no", "neither", "code"), stages.Inputs(doc_type="code")),
        (("no", "neither", "academic"), stages.Inputs(doc_type="academic")),
        (("no", "neither", "anything else"), stages.Inputs(doc_type="support")),
    ],
)
def test_the_chunking_tree_agrees_with_the_engine(
    answers: tuple[str, ...], inputs: stages.Inputs
) -> None:
    assert _chunking_leaf(*answers) == stages.select_chunking(inputs, VOCAB).primary.id
