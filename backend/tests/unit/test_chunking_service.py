"""Pure helpers of the chunking and embedding services, and the embedding recommender.

covers: F-CHK-02, F-EMB-05, F-EMB-07, F-EMB-08
"""

import math

import pytest

from retrivex.chunking import Chunk, ChunkConfig
from retrivex.config import Settings
from retrivex.db.models.project import Project
from retrivex.providers.embeddings import catalogue, recommend
from retrivex.services import chunking_service, embedding_service


def test_config_hash_depends_on_config_text_and_model_only() -> None:
    base = ChunkConfig()
    h = chunking_service.config_hash(base, "text")
    assert h == chunking_service.config_hash(ChunkConfig(), "text")
    assert h != chunking_service.config_hash(ChunkConfig(chunk_size=300), "text")
    assert h != chunking_service.config_hash(base, "text!")
    assert h != chunking_service.config_hash(base, "text", "llm=fake:x")
    assert len(h) == 64


def test_chunk_rows_move_embed_text_to_its_column() -> None:
    class Doc:
        id = "d"
        project_id = "p"

    chunks = [
        Chunk("a b c", 0, 5, 0, {"context": "ctx", "embed_text": "ctx\n\na b c"}),
        Chunk("d", 6, 7, 1, {}),
    ]
    rows = chunking_service.chunk_rows(Doc(), chunks, ChunkConfig(chunk_size=64, overlap=8), "h")  # type: ignore[arg-type]
    assert rows[0]["embed_text"] == "ctx\n\na b c" and rows[0]["chunk_metadata"] == {
        "context": "ctx"
    }
    assert rows[1]["embed_text"] is None
    assert rows[0]["token_count"] == 3
    assert (rows[0]["chunk_size"], rows[0]["chunk_overlap"], rows[0]["config_hash"]) == (64, 8, "h")
    assert rows[0]["id"] != rows[1]["id"]


def test_merge_contextual_sums_and_keeps_unknown_cost_unknown() -> None:
    a = {
        "llm_calls": 2,
        "cache_hits": 1,
        "failures": 0,
        "deterministic": 0,
        "cost_usd": 0.5,
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "provider": "p",
        "model": "m",
    }
    b = {**a, "llm_calls": 1, "cost_usd": 0.25, "provider": None}
    merged = chunking_service.merge_contextual(chunking_service.merge_contextual(None, a), b)
    assert merged["llm_calls"] == 3 and merged["prompt_tokens"] == 20 and merged["cost_usd"] == 0.75
    assert merged["provider"] == "p"
    unknown = chunking_service.merge_contextual(merged, {**a, "cost_usd": None})
    assert unknown["cost_usd"] is None
    assert chunking_service.merge_contextual(unknown, a)["cost_usd"] is None


def test_vector_literal_checks_length_and_finiteness() -> None:
    assert embedding_service.vector_literal([1, 0.5], 2) == "[1.0,0.5]"
    with pytest.raises(embedding_service.VectorError, match="1536"):
        embedding_service.vector_literal([0.1] * 1535, 1536)
    for bad in (math.nan, math.inf, -math.inf):
        with pytest.raises(embedding_service.VectorError):
            embedding_service.vector_literal([bad, 0.0], 2)


def test_ann_index_only_for_dimensions_that_have_one() -> None:
    assert [embedding_service.uses_ann_index(d) for d in (384, 768, 1024, 1536, 3072)] == [
        True,
        True,
        True,
        True,
        False,
    ]


def test_recommend_scores_by_matching_tags_then_tier() -> None:
    entries = catalogue.list_catalogue()
    tags, known = recommend.tags_for("Legal")
    assert known and "high_accuracy" in tags
    ranked = recommend.rank(entries, tags)
    keys = [(-s.score, -recommend.QUALITY_RANK[s.entry["quality_tier"]]) for s in ranked]
    assert keys == sorted(keys)
    assert all(s.score == len(s.matched) for s in ranked)
    assert recommend.tags_for("  Poetry ") == (("poetry",), False)
    # An offline tag: the standard-tier local models, then the baseline hash models.
    offline = recommend.rank(entries, ("offline",))
    assert [s.entry["id"] for s in offline[:4]] == [
        "BAAI/bge-small-en-v1.5",
        "all-MiniLM-L6-v2",
        "retrivex-hash-384",
        "retrivex-hash-768",
    ]
    assert all(s.score == 1 for s in offline[:4]) and offline[4].score == 0


def test_an_embedding_alias_resolves_to_the_catalogue_id() -> None:
    """Review A2-11: vectors are stored under the catalogue id, so the alias counted none."""
    settings = Settings(environment="test")
    project = Project(corpus_config={})
    resolve = chunking_service.resolve_embedding_model
    assert resolve(project, "embed-v4", settings) == "embed-v4.0"
    project = Project(corpus_config={"embedding_model": "embed-v4"})
    assert resolve(project, None, settings) == "embed-v4.0"
