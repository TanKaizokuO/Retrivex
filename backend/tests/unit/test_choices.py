"""The picks of a recommendation that a pipeline can use.

covers: X-CT-01, F-REC-01
"""

from typing import Any

import pytest

from retrivex.chunking.base import ChunkConfig
from retrivex.config import Settings
from retrivex.recommend import engine, vocabulary
from retrivex.recommend.choices import brief, choices_from
from retrivex.schemas.query import QueryRequest, RerankSpec
from retrivex.schemas.recommend import PipelineChoices

VOCAB = vocabulary.build(Settings(_env_file=None, llm_provider="fake"))
SIGNALS = {"total_words": 900.0, "heading_density": 0.05, "heading_depth": 3.0}
CODE = {"total_words": 900.0, "code_ratio": 0.8, "total_lines": 100.0}


def recommendation(**inputs: Any) -> dict[str, Any]:
    return engine.recommend(VOCAB, **inputs).as_dict()


def every_recommendation() -> list[dict[str, Any]]:
    out = [recommendation(signals=s) for s in (SIGNALS, CODE, {"total_words": 3.0})]
    for doc_type in VOCAB.as_dict()["enums"]["doc_types"]:
        for priority in vocabulary.PRIORITIES:
            for budget in vocabulary.BUDGETS:
                for size in vocabulary.CORPUS_SIZES:
                    out.append(
                        recommendation(
                            doc_type=doc_type, priority=priority, budget=budget, corpus_size=size
                        )
                    )
    return out


def test_picks_are_the_primaries_and_the_apis_take_them() -> None:
    for rec in every_recommendation():
        choices = choices_from(rec)
        assert choices is not None
        stages = rec["stages"]
        params = stages["chunking"]["primary"]["params"]
        assert choices["chunking"] == {k: params[k] for k in ("method", "chunk_size", "overlap")}
        ChunkConfig.model_validate(choices["chunking"])
        assert choices["retrieval"]["strategy"] == stages["retrieval"]["primary"]["id"]
        assert choices["embedding_model"] == stages["embedding"]["primary"]["id"]
        rerank = choices["reranking"]
        if stages["reranking"]["primary"]["id"] == "none":
            assert rerank is None
        else:
            assert rerank["method"] == stages["reranking"]["primary"]["id"]
            RerankSpec.model_validate(rerank)
        QueryRequest(
            query="q",
            method=choices["retrieval"]["strategy"],
            augmentation=choices["retrieval"]["augmentation"],
        )
        assert PipelineChoices.model_validate(choices).model_dump() == choices


def test_a_failed_recommendation_has_no_picks() -> None:
    failed = {"status": "failed", "error": "The pipeline recommendation could not be built"}
    assert choices_from(failed) is None
    assert brief(failed) == {**failed, "confidence": None}


def test_brief_keeps_status_and_overall_confidence() -> None:
    rec = recommendation(signals=SIGNALS)
    assert brief(rec) == {
        "status": "ok",
        "error": None,
        "confidence": rec["confidence"]["overall"],
    }


def test_no_reranker_is_null() -> None:
    rec = recommendation(signals=SIGNALS, reranking_for="text-embedding-3-small")
    assert rec["stages"]["reranking"]["primary"]["id"] == "none"
    assert choices_from(rec)["reranking"] is None  # type: ignore[index]


def test_cascade_parameters_are_not_nested_twice() -> None:
    rec = recommendation(corpus_size="large")
    assert rec["stages"]["reranking"]["primary"]["id"] == "cascade"
    picked = choices_from(rec)["reranking"]  # type: ignore[index]
    assert picked["method"] == "cascade"
    assert set(picked["parameters"]) == {"stages"}
    assert picked["parameters"] == rec["stages"]["reranking"]["primary"]["params"]["parameters"]


@pytest.mark.parametrize(
    ("strategy", "augmentations", "expected"),
    [
        ("hybrid", ["bm25_boost", "query_expansion", "hyde"], "expansion"),
        ("hybrid", ["multi_query", "hyde"], "multi_query"),
        ("hybrid", ["hyde"], "hyde"),
        ("hybrid", ["bm25_boost", "sub_query"], None),
        ("hybrid", [], None),
        ("hyde", ["multi_query"], None),
        ("multi_query", ["hyde"], None),
        ("query_expansion", ["hyde"], None),
    ],
)
def test_augmentation_is_the_first_one_the_query_api_runs(
    strategy: str, augmentations: list[str], expected: str | None
) -> None:
    rec = recommendation(signals=SIGNALS)
    rec["stages"]["retrieval"]["primary"]["params"] = {"strategy": strategy}
    rec["stages"]["retrieval"]["augmentations"] = [{"id": a} for a in augmentations]
    assert choices_from(rec)["retrieval"]["augmentation"] == expected  # type: ignore[index]
