"""The recommendation engine, the profile modifiers and the base-strategy suggestions.

covers: F-REC-01, F-REC-02, F-REC-03, F-REC-04, F-REC-05, F-REC-06, F-REC-07, F-REC-08
covers: F-SUG-03, F-SUG-04, F-SUG-06

Rule acceptance criteria run against `ALL`, a vocabulary where every technique can run, so the
rules are tested apart from what this environment happens to have installed.
"""

import itertools
from dataclasses import replace
from typing import Any

import pytest

from retrivex.analysis.classify import DOC_TYPES
from retrivex.analysis.profile import profile_metrics, profile_text
from retrivex.analysis.signals import compute_signals
from retrivex.chunking.base import ChunkConfig
from retrivex.config import Settings
from retrivex.recommend import engine, suggest, vocabulary
from retrivex.recommend.modifiers import apply_modifiers
from retrivex.recommend.stages import budget_gate
from retrivex.recommend.vocabulary import STAGES, Vocabulary
from retrivex.rerank import registry as rerank_registry
from retrivex.schemas.recommend import RecommendationOut

SETTINGS = Settings(_env_file=None, llm_provider="fake")
DEFAULT = vocabulary.build(SETTINGS)
ALL = Vocabulary(
    [replace(t, status="available", reason=None) for t in DEFAULT.techniques], SETTINGS
)

SIGNALS: dict[str, dict[str, float]] = {
    "empty": {},
    "code": {"total_words": 400, "code_ratio": 0.6},
    "headings": {
        "total_words": 900,
        "heading_density": 0.06,
        "heading_depth": 3,
        "avg_paragraph_sentences": 4,
        "avg_sentence_length": 18,
    },
    "dense_large": {
        "total_words": 600_000,
        "avg_sentence_length": 30,
        "cross_ref_ratio": 0.08,
        "named_entity_density": 0.05,
        "formula_ratio": 0.03,
        "table_ratio": 0.2,
        "comparison_patterns": 0.05,
        "vocabulary_diversity": 0.8,
        "question_density": 0.1,
    },
}


def run(vocab: Vocabulary = ALL, signals: dict[str, float] | None = None, **kw: Any) -> Any:
    return engine.recommend(vocab, signals=signals, **kw)


def augment_ids(rec: Any, stage: str) -> dict[str, float]:
    return {a.id: a.strength for a in rec.stages[stage].augmentations}


def emitted(rec: Any) -> list[tuple[str, str]]:
    """Every technique id the recommendation tells the caller to use."""
    out = [(s, tid) for s in STAGES for tid in rec.stages[s].chosen_ids()]
    cascade = rec.stages["reranking"].primary.params.get("parameters", {}).get("stages", [])
    out += [("reranking", stage["method"]) for stage in cascade]
    out += [(a["stage"], a["technique"]) for a in rec.alternatives]
    return out


def matrix() -> Any:
    for signals, priority, budget, size, doc_type in itertools.product(
        [None, *SIGNALS.values()],
        vocabulary.PRIORITIES,
        ("free", "low", "moderate", "unlimited"),
        vocabulary.CORPUS_SIZES,
        ("general", "legal", "academic", "code"),
    ):
        yield {
            "signals": signals,
            "priority": priority,
            "budget": budget,
            "corpus_size": size,
            "doc_type": doc_type,
        }


@pytest.mark.parametrize("vocab", [DEFAULT, ALL], ids=["offline", "everything"])
def test_every_emitted_id_is_available_and_the_rest_have_a_why_not(vocab: Vocabulary) -> None:
    for kwargs in matrix():
        for query_type in ("factoid", "multi-hop", "conversational"):
            rec = run(vocab, has_gpu=True, has_metadata=True, query_type=query_type, **kwargs)
            for stage, tid in emitted(rec):
                assert vocab.is_available(stage, tid), (stage, tid, kwargs)  # type: ignore[arg-type]
                assert budget_gate(stage, tid, kwargs["budget"]) is None  # type: ignore[arg-type]
            for stage in STAGES:
                chosen = set(rec.stages[stage].chosen_ids())
                rejected = [w["technique"] for w in rec.why_not if w["stage"] == stage]
                assert sorted(rejected) == sorted(set(vocab.ids(stage)) - chosen), (stage, kwargs)
            assert all(w["reason"] for w in rec.why_not)
            confidences = [
                c.confidence
                for s in STAGES
                for c in (rec.stages[s].primary, *rec.stages[s].augmentations)
            ]
            assert all(0 <= c <= 1 for c in (*confidences, rec.overall_confidence))


def test_output_is_deterministic_and_matches_the_response_schema() -> None:
    for signals in (None, *SIGNALS.values()):
        first = run(DEFAULT, signals).as_dict()
        assert first == run(DEFAULT, signals).as_dict()
        # Stored (analysis) and served (response model) recommendations have the same shape.
        assert RecommendationOut.model_validate(first).model_dump() == first
        for stage in STAGES:
            assert first["stages"][stage]["primary"]["reasons"]


def test_profile_why_not_entries_cite_signal_values() -> None:
    rec = run(DEFAULT, SIGNALS["headings"])
    assert all(w["signals"] for w in rec.why_not)
    semantic = next(
        w for w in rec.why_not if (w["stage"], w["technique"]) == ("chunking", "semantic")
    )
    assert semantic["signals"] == {"avg_sentence_length": 18}
    assert "18" in semantic["reason"]
    assert {w["stage"] for w in rec.why_not} == set(STAGES)


# -- confidence (F-REC-06) -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("signal", "values", "pick"),
    [
        ("code_ratio", (0.31, 0.45, 0.6), lambda r: r.stages["chunking"].primary),
        ("question_density", (0.06, 0.08, 0.1), lambda r: r.stages["chunking"].primary),
        ("total_words", (51_000, 70_000, 100_000), lambda r: r.stages["reranking"].primary),
        ("comparison_patterns", (0.021, 0.03, 0.04), lambda r: next(
            a for a in r.stages["retrieval"].augmentations if a.id == "sub_query")),
    ],
)  # fmt: skip
def test_confidence_grows_with_the_signal_margin(
    signal: str, values: tuple[float, ...], pick: Any
) -> None:
    got = [pick(run(signals={"total_words": 900, signal: v})).confidence for v in values]
    assert got == sorted(got) and len(set(got)) == len(got), got
    assert got[0] >= 0.6 and got[-1] <= 0.95


def test_overall_confidence_is_the_mean_of_every_selected_technique() -> None:
    rec = run(signals=SIGNALS["dense_large"])
    chosen = [
        c.confidence for s in STAGES for c in (rec.stages[s].primary, *rec.stages[s].augmentations)
    ]
    assert rec.overall_confidence == round(sum(chosen) / len(chosen), 2)
    assert rec.as_dict()["confidence"]["scale"]["points"]


# -- stage rules (spec acceptance criteria) --------------------------------------------------------


@pytest.mark.parametrize(
    ("signals", "method", "size", "overlap"),
    [
        ({"total_words": 500, "code_ratio": 0.4}, "code_aware", 400, 0),
        ({}, "recursive", 512, 50),
        (
            {"total_words": 500, "heading_density": 0.04, "code_ratio": 0.1,
             "avg_paragraph_sentences": 3},
            "heading_based", 600, 75,
        ),
    ],
)  # fmt: skip
def test_chunking_primary(signals: dict[str, float], method: str, size: int, overlap: int) -> None:
    primary = run(DEFAULT, signals).stages["chunking"].primary
    assert (primary.id, primary.params["chunk_size"], primary.params["overlap"]) == (
        method, size, overlap,
    )  # fmt: skip
    ChunkConfig(method=method, chunk_size=size, overlap=overlap)


def test_chunking_augmentations() -> None:
    assert augment_ids(run(signals={"heading_depth": 2}), "chunking")["parent_child"] == 0.75
    xref = run(signals={"cross_ref_ratio": 0.03})
    assert augment_ids(xref, "chunking") == {"summary_augmented": 0.65}
    assert "formula_preserving" not in augment_ids(
        run(signals={"formula_ratio": 0.005}), "chunking"
    )
    # Not executable here: recorded as skipped with the reason, never chosen.
    offline = run(DEFAULT, {"formula_ratio": 0.02}).stages["chunking"]
    assert [s.id for s in offline.skipped] == ["formula_preserving"]
    assert "formula_preserving" not in offline.chosen_ids()


def test_retrieval_rules() -> None:
    small = run(signals={"vocabulary_diversity": 0.75}, corpus_size="small")
    primary = small.stages["retrieval"].primary
    assert (primary.id, primary.strength) == ("semantic", 0.7)
    medium = augment_ids(run(signals={"total_words": 10}), "retrieval")
    assert medium["contextual_retrieval"] == 0.8
    large = augment_ids(run(signals={"total_words": 10}, corpus_size="large"), "retrieval")
    assert large["document_summary"] == 0.75
    linked = augment_ids(
        run(signals={"cross_ref_ratio": 0.06, "named_entity_density": 0.04}), "retrieval"
    )
    assert (linked["graph_rag"], linked["multi_hop"]) == (0.6, 0.65)
    free = run(signals={"total_words": 10}, budget="free")
    assert "contextual_retrieval" not in augment_ids(free, "retrieval")
    assert any(s.id == "contextual_retrieval" for s in free.stages["retrieval"].skipped)


def test_reranking_rules() -> None:
    cascade = run(signals={"total_words": 60_000}).stages["reranking"].primary
    assert cascade.id == "cascade"
    assert [s["method"] for s in cascade.params["parameters"]["stages"]] == [
        "flashrank", "cross_encoder",
    ]  # fmt: skip
    fast = run(signals={"total_words": 60_000}, priority="speed")
    assert fast.stages["reranking"].primary.id == "flashrank"
    headed = augment_ids(run(signals={"heading_density": 0.03}), "reranking")
    assert headed == {"lost_in_middle": 0.9, "diversity": 0.7}


def test_cascade_parameters_are_accepted_by_the_rerank_registry() -> None:
    rec = run(DEFAULT, {"total_words": 60_000})
    params = rec.stages["reranking"].primary.params
    assert [s["method"] for s in params["parameters"]["stages"]] == ["flashrank", "llm_pointwise"]
    built = rerank_registry.build(
        params["method"], None, params["parameters"], rerank_registry.BuildContext(SETTINGS)
    )
    assert built is not None


@pytest.mark.parametrize(
    ("signals", "kwargs", "model"),
    [
        ({}, {"budget": "free", "has_gpu": True}, "bge-m3"),
        ({}, {"budget": "free"}, "all-MiniLM-L6-v2"),
        ({"code_ratio": 0.25}, {}, "jina-embeddings-v3"),
        ({}, {"doc_type": "legal"}, "voyage-3-large"),
        ({}, {}, "text-embedding-3-small"),
    ],
)
def test_embedding_rules(signals: dict[str, float], kwargs: dict[str, Any], model: str) -> None:
    assert run(signals=signals, **kwargs).stages["embedding"].primary.id == model


def test_an_unavailable_model_is_replaced_and_the_substitution_is_stated() -> None:
    stage = run(DEFAULT, {"total_words": 100}, doc_type="legal").stages["embedding"]
    assert stage.primary.id == "retrivex-hash-384"
    assert stage.primary.fallback_from == "voyage-3-large"
    assert stage.primary.confidence <= 0.5
    assert "voyage-3-large" in " ".join(stage.primary.reasons)
    assert stage.extra["ranking"][1] == "retrivex-hash-768"  # the next best is listed too


def test_requirements_path() -> None:
    legal = run(doc_type="legal")
    assert legal.stages["chunking"].primary.id == "semantic"
    assert legal.stages["embedding"].primary.id == "voyage-3-large"
    fast = run(priority="speed")
    assert [fast.stages[s].primary.id for s in ("chunking", "retrieval", "reranking")] == [
        "recursive", "semantic", "flashrank",
    ]  # fmt: skip
    assert run(query_type="multi-hop").stages["retrieval"].primary.id == "sub_query"
    big = run(corpus_size="large", has_metadata=True)
    assert big.stages["retrieval"].primary.id == "metadata_filter"
    assert run(budget="free", has_gpu=True).stages["reranking"].primary.id == "bge"
    assert run(doc_type="support").stages["chunking"].primary.id == "recursive"
    assert run(doc_type="memo").stages["chunking"].primary.id == "recursive"


def test_cost_and_latency_estimates_are_numeric() -> None:
    assert engine.format_cost(0.0001) == "<$0.001"
    assert engine.format_cost(0.0123) == "~$0.012"
    listwise = run(budget="unlimited").estimates
    assert listwise["latency_ms"] >= 2200
    assert listwise["cost_per_query_usd"] > 0
    assert listwise["ingestion_cost_usd"] is None  # no corpus size without a profile
    profiled = run(DEFAULT, SIGNALS["headings"]).estimates
    assert profiled["ingestion_cost_usd"] is not None and profiled["estimated_chunks"] > 0


def test_summary_names_the_type_and_every_technique() -> None:
    rec = run(signals={"total_words": 900, "heading_depth": 2}, doc_type="legal")
    assert rec.summary.startswith("Legal content")
    for stage in STAGES:
        for tid in rec.stages[stage].chosen_ids():
            assert tid in rec.summary


# -- modifiers (F-SUG-04) --------------------------------------------------------------------------


def metrics(**kw: Any) -> dict[str, Any]:
    return {
        "total_words": 5000, "repetition_score": 0.0, "has_complex_structure": False,
        "content_density": 100.0, "language_complexity": "simple", "code_block_count": 0, **kw,
    }  # fmt: skip


def test_modifiers() -> None:
    repeated = apply_modifiers("recursive", 500, 50, metrics(repetition_score=0.35))
    assert repeated.method == "semantic" and repeated.warnings
    both = apply_modifiers(
        "recursive", 500, 50, metrics(repetition_score=0.35, has_complex_structure=True)
    )
    assert (both.method, both.method_rule) == ("heading_based", "modifier_complex_structure")
    assert apply_modifiers("recursive", 500, 50, metrics(content_density=2500)).chunk_size == 600
    short = apply_modifiers("semantic", 500, 75, metrics(total_words=300))
    assert short.chunk_size == 300 and short.warnings
    capped = apply_modifiers("semantic", 400, 100, metrics(total_words=300))
    assert (capped.chunk_size, capped.overlap) == (200, 50)


def test_modifiers_keep_code_aware_and_ignore_missing_profiles() -> None:
    code = apply_modifiers(
        "code_aware", 400, 0, metrics(repetition_score=0.9, has_complex_structure=True)
    )
    assert (code.method, code.overlap) == ("code_aware", 0)
    for nothing in (None, metrics(total_words=0)):
        assert apply_modifiers("recursive", 512, 50, nothing).chunk_size == 512


def test_short_text_does_not_shrink_code_aware_chunks() -> None:
    code = apply_modifiers("code_aware", 400, 0, metrics(total_words=300))
    assert (code.method, code.chunk_size, code.overlap) == ("code_aware", 400, 0)
    assert code.notes == () and code.warnings == ()
    # The input stays the corpus total, and every other method still shrinks.
    assert apply_modifiers("recursive", 500, 50, metrics(total_words=499)).chunk_size == 300
    assert apply_modifiers("recursive", 500, 50, metrics(total_words=500)).chunk_size == 500


def test_modifiers_reach_the_chunking_stage() -> None:
    signals = {"total_words": 300}
    rec = run(DEFAULT, signals, metrics=metrics(total_words=300, has_complex_structure=True))
    primary = rec.stages["chunking"].primary
    assert (primary.id, primary.rule_id) == ("heading_based", "modifier_complex_structure")
    assert rec.as_dict()["warnings"]


def test_one_text_and_a_corpus_of_one_give_the_profiler_values() -> None:
    text = "# T\n\n" + "A short sentence about the system. " * 40
    profile = profile_text(text)
    for key, value in profile_metrics([text]).items():
        assert profile[key] == value
    assert profile["content_signals"] == compute_signals(text)


# -- suggestions (F-SUG-03) ------------------------------------------------------------------------


def suggestion(doc_type: str = "general", text: str = "Plain words here. " * 30, **kw: Any) -> Any:
    profile = profile_text(text, doc_type)
    return suggest.suggest(
        DEFAULT,
        signals=profile["content_signals"],
        metrics={**profile_metrics([text]), **kw},
        doc_type=doc_type,
    )


def test_base_rules_cover_every_document_type() -> None:
    assert set(suggest.BASE_RULES) == set(DOC_TYPES)
    legal, code = suggest.base_rule("legal"), suggest.base_rule("code")
    assert (legal.method, legal.size, legal.overlap, legal.embedding_type) == (
        "semantic", 500, 75, "legal",
    )  # fmt: skip
    assert (code.method, code.size, code.overlap) == ("code_aware", 650, 65)
    assert suggest.base_rule("memo") == suggest.base_rule("general")


@pytest.mark.parametrize("doc_type", [*DOC_TYPES, "memo"])
def test_primary_is_the_engine_and_alternatives_are_two_other_types(doc_type: str) -> None:
    result = suggestion(doc_type)
    primary, alternatives = result["primary"], result["alternatives"]
    assert primary["doc_type"] == doc_type
    assert (
        primary["chunking_method"]
        == result["recommendation"]["stages"]["chunking"]["primary"]["id"]
    )
    types = [a["doc_type"] for a in alternatives]
    assert len(set(types)) == 2
    assert (doc_type if doc_type != "memo" else "general") not in types
    for alt in alternatives:
        assert alt["confidence"] == round(suggest.base_rule(alt["doc_type"]).confidence * 0.8, 2)
    for item in (primary, *alternatives):
        assert DEFAULT.is_available("chunking", item["chunking_method"])
        assert DEFAULT.is_available("retrieval", item["retrieval_strategy"])
        assert DEFAULT.is_available("embedding", item["embedding_model"])
        assert rerank_registry.get_info(item["reranker"])


def test_alternatives_are_ranked_by_relevance() -> None:
    code = suggestion(text="Intro.\n\n```\nx = 1\n```\n\nMore words follow here.")
    assert code["alternatives"][0]["doc_type"] == "code"
    questions = suggestion(text="How do I reset it?\nWhy is it slow?\nWhat is this?\n" * 5)
    assert questions["alternatives"][0]["doc_type"] == "support"
    scores = [a["relevance"] for a in questions["alternatives"]]
    assert scores == sorted(scores, reverse=True)
