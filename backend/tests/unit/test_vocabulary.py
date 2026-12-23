"""The one vocabulary, built from the live registries.

covers: F-REC-01, F-REC-02, F-REC-03, F-REC-04, F-REC-05
"""

from retrivex.chunking import registry as chunking_registry
from retrivex.config import Settings
from retrivex.providers.embeddings.catalogue import UNSUPPORTED_MODELS, list_catalogue
from retrivex.recommend import vocabulary
from retrivex.recommend.vocabulary import STAGES
from retrivex.rerank import registry as rerank_registry
from retrivex.retrieval import registry as retrieval_registry

SETTINGS = Settings(_env_file=None, llm_provider="fake")
VOCAB = vocabulary.build(SETTINGS)


def test_every_registry_entry_is_listed_with_its_availability() -> None:
    for spec in chunking_registry.list_specs():
        assert VOCAB.is_available("chunking", spec.name) == spec.implemented
    for info in retrieval_registry.list_strategies():
        assert VOCAB.is_available("retrieval", info.name) == info.available
    for entry in rerank_registry.list_methods():
        assert VOCAB.is_available("reranking", str(entry["name"])) == entry["available"]
    for entry in list_catalogue(SETTINGS):
        assert VOCAB.is_available("embedding", entry["id"]) == entry["available"]
    for model_id in (*UNSUPPORTED_MODELS, "voyage-code-3"):
        assert not VOCAB.is_available("embedding", model_id)


def test_ids_are_unique_and_unavailable_entries_say_why() -> None:
    for stage in STAGES:
        ids = VOCAB.ids(stage)
        assert len(ids) == len(set(ids))
        for tech in VOCAB.stage(stage):
            if not tech.available:
                assert tech.reason, tech.id


def test_recommender_techniques_execute_as_an_available_registry_entry() -> None:
    for tech in VOCAB.techniques:
        if tech.origin != "recommender" or not tech.available:
            continue
        assert tech.executes_as is not None, tech.id
        stage, target = tech.executes_as.split(":")
        assert VOCAB.is_available(stage, target), tech.id  # type: ignore[arg-type]


def test_no_reranker_is_the_last_reranking_choice_and_not_a_registry_method() -> None:
    last = VOCAB.stage("reranking")[-1]
    assert (last.id, last.label, last.available) == ("none", "No reranker", True)
    assert (last.origin, last.executes_as) == ("recommender", "reranking:none")
    assert "none" not in {m["name"] for m in rerank_registry.list_methods()}


def test_only_the_hash_models_are_not_real_embedders() -> None:
    assert not vocabulary.is_real_embedder("retrivex-hash-384")
    assert not vocabulary.is_real_embedder("retrivex-hash-768")
    for model in ("BAAI/bge-small-en-v1.5", "embed-v4", "text-embedding-3-small", "jina-x"):
        assert vocabulary.is_real_embedder(model), model


def test_spec_names_are_aliases_of_one_id() -> None:
    for stage, alias, canonical in (
        ("retrieval", "dense", "semantic"),
        ("retrieval", "query_decomposition", "sub_query"),
        ("retrieval", "document_summary_index", "document_summary"),
        ("retrieval", "metadata_filtering", "metadata_filter"),
        ("reranking", "mmr_diversity", "diversity"),
        ("reranking", "listwise_llm", "llm_listwise"),
    ):
        found = VOCAB.get(stage, alias)  # type: ignore[arg-type]
        assert found is not None and found.id == canonical


def test_a_key_makes_hosted_models_available() -> None:
    unlisted = vocabulary.build(Settings(_env_file=None, openai_api_key="test-key"))
    assert not unlisted.is_available("embedding", "text-embedding-3-small")
    keyed = vocabulary.build(
        Settings(
            _env_file=None,
            openai_api_key="test-key",
            allowed_embedding_models=["text-embedding-3-small"],
        )
    )
    assert keyed.is_available("embedding", "text-embedding-3-small")
    assert not VOCAB.is_available("embedding", "text-embedding-3-small")


def test_llm_techniques_need_a_usable_llm() -> None:
    broken = vocabulary.build(Settings(_env_file=None, llm_provider="openai_compat"))
    for stage, tid in (("retrieval", "hyde"), ("reranking", "llm_listwise")):
        tech = broken.get(stage, tid)  # type: ignore[arg-type]
        assert tech is not None and not tech.available and tech.reason
        assert VOCAB.is_available(stage, tid)  # type: ignore[arg-type]
    assert broken.is_available("retrieval", "hybrid")


def test_node_types_enums_and_defaults() -> None:
    out = VOCAB.as_dict()
    assert [n["type"] for n in out["node_types"]] == [
        "source", "chunker", "embedder", "vector_store", "retriever", "reranker", "generator",
    ]  # fmt: skip
    assert "support" in out["enums"]["doc_types"]
    assert (out["defaults"]["chunk_size"], out["defaults"]["overlap"]) == (512, 50)
