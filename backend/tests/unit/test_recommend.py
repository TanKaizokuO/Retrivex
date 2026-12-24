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
from retrivex.cost.pricing import RERANK_PRICE_PER_QUERY
from retrivex.providers.embeddings import catalogue
from retrivex.recommend import engine, evidence, explain, stages, suggest, vocabulary
from retrivex.recommend.modifiers import apply_modifiers
from retrivex.recommend.stages import budget_gate
from retrivex.recommend.vocabulary import STAGES, Vocabulary, is_real_embedder
from retrivex.rerank import registry as rerank_registry
from retrivex.rerank.base import RerankerInvalid
from retrivex.schemas.recommend import RecommendationOut

SETTINGS = Settings(_env_file=None, llm_provider="fake")
DEFAULT = vocabulary.build(SETTINGS)
ALL = Vocabulary(
    [replace(t, status="available", reason=None) for t in DEFAULT.techniques], SETTINGS
)
# Every reranker, but only the offline hash embedders: the reranking rules apply after those only.
HASH_ONLY = Vocabulary(
    [
        replace(t, status="unavailable", reason="not in this test")
        if t.stage == "embedding" and is_real_embedder(t.id)
        else t
        for t in ALL.techniques
    ],
    SETTINGS,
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
        ("total_words", (51_000, 70_000, 100_000), lambda r: r.stages["reranking"].primary),
        ("comparison_patterns", (0.021, 0.03, 0.04), lambda r: next(
            a for a in r.stages["retrieval"].augmentations if a.id == "sub_query")),
    ],
)  # fmt: skip
def test_confidence_grows_with_the_signal_margin(
    signal: str, values: tuple[float, ...], pick: Any
) -> None:
    got = [pick(run(HASH_ONLY, {"total_words": 900, signal: v})).confidence for v in values]
    assert got == sorted(got) and len(set(got)) == len(got), got
    assert got[0] >= 0.6 and got[-1] <= 0.95


def test_a_dropped_rule_leaves_the_default_confidence() -> None:
    for density in (0.06, 0.08, 0.1):
        primary = run(signals={"total_words": 900, "question_density": density}).stages["chunking"]
        assert (primary.primary.id, primary.primary.confidence) == ("recursive", 0.5)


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
            "recursive", 512, 50,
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
    # The other entry is a chunking rule's suggestion that is no longer the pick (R4).
    assert [s.id for s in offline.skipped if s.status != "not_supported"] == ["formula_preserving"]
    assert [s.id for s in offline.skipped if s.status == "not_supported"] == ["sentence_window"]
    assert "formula_preserving" not in offline.chosen_ids()


def test_retrieval_rules() -> None:
    small = run(signals={"vocabulary_diversity": 0.75}, corpus_size="small")
    primary = small.stages["retrieval"].primary
    assert (primary.id, primary.rule_id) == ("hybrid", "default_hybrid")
    note = next(
        w for w in small.why_not if (w["stage"], w["technique"]) == ("retrieval", "semantic")
    )
    assert note["signals"] == {"vocabulary_diversity": 0.75} and "0.75" in note["reason"]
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
    cascade = run(HASH_ONLY, {"total_words": 60_000}).stages["reranking"].primary
    assert cascade.id == "cascade"
    assert [s["method"] for s in cascade.params["parameters"]["stages"]] == [
        "flashrank", "cross_encoder",
    ]  # fmt: skip
    fast = run(HASH_ONLY, {"total_words": 60_000}, priority="speed")
    assert fast.stages["reranking"].primary.id == "flashrank"
    headed = augment_ids(run(HASH_ONLY, {"heading_density": 0.03}), "reranking")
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
    fast = run(HASH_ONLY, priority="speed")
    assert [fast.stages[s].primary.id for s in ("chunking", "retrieval", "reranking")] == [
        "recursive", "semantic", "flashrank",
    ]  # fmt: skip
    assert run(query_type="multi-hop").stages["retrieval"].primary.id == "sub_query"
    big = run(corpus_size="large", has_metadata=True)
    assert big.stages["retrieval"].primary.id == "metadata_filter"
    assert run(HASH_ONLY, budget="free", has_gpu=True).stages["reranking"].primary.id == "bge"
    assert run(doc_type="support").stages["chunking"].primary.id == "recursive"
    assert run(doc_type="memo").stages["chunking"].primary.id == "recursive"


def test_cost_and_latency_estimates_are_numeric() -> None:
    assert engine.format_cost(0.0001) == "<$0.001"
    assert engine.format_cost(0.0123) == "~$0.012"
    listwise = run(HASH_ONLY, budget="unlimited").estimates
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
            assert ("no reranker" if tid == "none" else tid) in rec.summary


# -- the evidence-based rules (R4) -----------------------------------------------------------------


def reranker_inputs() -> Any:
    for signals, priority, budget, size, gpu in itertools.product(
        [None, *SIGNALS.values()],
        vocabulary.PRIORITIES,
        vocabulary.BUDGETS,
        vocabulary.CORPUS_SIZES,
        (False, True),
    ):
        yield stages.Inputs(
            signals=signals, priority=priority, budget=budget, corpus_size=size, has_gpu=gpu
        )


def test_after_a_neural_embedder_there_is_no_reranker() -> None:
    for inputs in reranker_inputs():
        real = replace(inputs, real_embedder=True, embedder="BAAI/bge-small-en-v1.5")
        primary = stages.select_reranking(real, ALL).primary
        assert (primary.id, primary.params, primary.rule_id) == (
            "none", {"method": "none"}, "no_rerank_real_embedder",
        )  # fmt: skip
        assert (primary.confidence, primary.fallback_from) == (0.5, None)
        assert primary.reasons[0].startswith("No reranker: BAAI/bge-small-en-v1.5 already")
        # Augmentations are what they are after the hash embedder.
        others = stages.select_reranking(inputs, ALL).augmentations
        assert [a.id for a in stages.select_reranking(real, ALL).augmentations] == [
            a.id for a in others
        ]


def _hash_reranker(inputs: stages.Inputs) -> str:
    """The reranking rules as they were before R4, with every reranker able to run."""
    large = inputs.sig("total_words") > 50_000
    if inputs.signals is not None:
        if inputs.priority != "speed" and large:
            return "cascade"
        return {"accuracy": "cross_encoder", "speed": "flashrank"}.get(inputs.priority, "bge")
    if inputs.priority == "speed":
        return "flashrank"
    if inputs.budget == "free":
        return "bge" if inputs.has_gpu else "cross_encoder"
    if inputs.budget == "unlimited" and inputs.priority == "accuracy":
        return "llm_listwise"
    return "cascade" if inputs.corpus_size == "large" else "cross_encoder"


def test_after_the_hash_embedder_the_reranker_is_chosen_as_before() -> None:
    for inputs in reranker_inputs():
        assert stages.select_reranking(inputs, ALL).primary.id == _hash_reranker(inputs), inputs


def test_no_word_based_rerank_is_offered_after_any_neural_embedder() -> None:
    seen: set[str] = set()
    for kwargs in matrix():
        rec = run(ALL, has_gpu=True, **kwargs)
        model = rec.stages["embedding"].primary.id
        if not is_real_embedder(model):
            continue
        seen.add(model)
        reranking = {tid for stage, tid in emitted(rec) if stage == "reranking"}
        assert reranking.isdisjoint({"bm25", "flashrank", "cascade"}), kwargs
        assert rec.stages["reranking"].primary.id == "none"
        why = {w["technique"]: w["reason"] for w in rec.why_not if w["stage"] == "reranking"}
        assert why["bm25"] == evidence.NOT_PICKED_AFTER_NEURAL["bm25"]
        assert why["cross_encoder"] == evidence.NOT_PICKED_AFTER_NEURAL["cross_encoder"]
    assert len(seen) > 3


def test_the_cross_encoder_is_the_first_alternative_with_its_figures() -> None:
    rec = run(ALL, {"total_words": 900})
    reranking = [a for a in rec.alternatives if a["stage"] == "reranking"]
    assert [a["technique"] for a in reranking] == ["cross_encoder", "bge"]
    assert all(evidence.CROSS_ENCODER_FINDING in a["reason"] for a in reranking)
    hashed = run(HASH_ONLY, {"total_words": 900})
    assert [a["technique"] for a in hashed.alternatives if a["stage"] == "reranking"] == [
        "flashrank", "llm_pointwise",
    ]  # fmt: skip


CHUNKING_SIGNALS: list[dict[str, float]] = [
    *SIGNALS.values(),
    {"total_words": 900, "heading_depth": 4, "avg_paragraph_sentences": 5},
    {"total_words": 900, "question_density": 0.2},
    {"total_words": 900, "avg_sentence_length": 30},
    {"total_words": 900, "avg_sentence_length": 10, "avg_paragraph_sentences": 2},
    {"total_words": 900, "table_ratio": 0.3, "avg_sentence_length": 18},
    {"total_words": 900, "code_ratio": 0.31},
    {"total_words": 90_000, "code_ratio": 0.9, "heading_density": 0.2},
]


def test_the_chunking_pick_is_the_default_or_code_aware_and_the_rest_are_skipped() -> None:
    profiles = [
        metrics(),
        metrics(total_words=300, content_density=2500, language_complexity="complex"),
        metrics(repetition_score=0.5),
        metrics(has_complex_structure=True),
        None,
    ]
    for signals, doc_type, profile, vocab in itertools.product(
        CHUNKING_SIGNALS, DOC_TYPES, profiles, (DEFAULT, ALL)
    ):
        rec = run(vocab, signals, doc_type=doc_type, metrics=profile)
        stage = rec.stages["chunking"]
        pick = (stage.primary.id, stage.primary.params["chunk_size"],
                stage.primary.params["overlap"])  # fmt: skip
        assert pick in {("recursive", 512, 50), ("code_aware", 400, 0)}, (signals, doc_type)
        assert (pick[0] == "code_aware") == (signals.get("code_ratio", 0) > 0.3)
        assert stage.extra["warnings"] == []
        # Whatever the decision function or a modifier would have chosen is accounted for.
        decision = stage.extra["decision"]
        changed = apply_modifiers(
            decision["method"], decision["chunk_size"], decision["overlap"], profile
        )
        skipped = {s.id for s in stage.skipped if s.status == "not_supported"}
        assert skipped == {decision["method"], changed.method} - {pick[0]}
        for entry in stage.skipped:
            why = next(w for w in rec.why_not if w["technique"] == entry.id)
            assert (why["status"], why["reason"]) == (entry.status, entry.reason)


@pytest.mark.parametrize(
    ("signals", "doc_type", "profile", "method", "words"),
    [
        ({"heading_density": 0.06, "avg_paragraph_sentences": 4}, "general", None,
         "heading_based", ("headings (heading_density 0.06)", "did not beat", "did favour it")),
        ({}, "support", None, "paragraph",
         ("support_qa (document type support)", "did not beat", "did favour it")),
        ({}, "general", {"has_complex_structure": True}, "heading_based",
         ("modifier_complex_structure", "did not beat")),
        ({"question_density": 0.1}, "general", None, "sentence_window",
         ("questions (question_density 0.1)", "has not been measured")),
    ],
)  # fmt: skip
def test_a_skipped_chunker_says_what_the_benchmark_showed(
    signals: dict[str, float],
    doc_type: str,
    profile: dict[str, Any] | None,
    method: str,
    words: tuple[str, ...],
) -> None:
    base = {"total_words": 900, "avg_sentence_length": 18, "avg_paragraph_sentences": 4}
    rec = run(
        DEFAULT,
        {**base, **signals},
        doc_type=doc_type,
        metrics=None if profile is None else metrics(**profile),
    )
    reason = next(s.reason for s in rec.stages["chunking"].skipped if s.id == method)
    assert all(w in reason for w in words), reason
    # The hash clause only where the hash favoured the rule's chunker.
    assert ("did favour it" in reason) == ("did favour it" in words)


def test_no_reranker_carries_no_rerank_fee() -> None:
    real = run(ALL, SIGNALS["headings"]).estimates
    hashed = run(HASH_ONLY, SIGNALS["headings"]).estimates
    assert not real["cost_breakdown"].get("rerank")
    assert hashed["cost_breakdown"]["rerank"] == 0  # the rule's reranker runs offline: no fee
    assert real["latency_ms"] == engine.BASE_LATENCY_MS


def test_an_llm_reranker_is_priced_by_its_model_calls() -> None:
    listwise = run(HASH_ONLY, budget="unlimited")
    assert listwise.stages["reranking"].primary.id == "llm_listwise"
    fee = listwise.estimates["cost_breakdown"]["rerank"]
    assert fee > 0 and fee != RERANK_PRICE_PER_QUERY  # its tokens, not a flat per-search rate


def test_no_reranker_is_not_a_method_a_request_can_name() -> None:
    with pytest.raises(RerankerInvalid):
        rerank_registry.get_info("none")
    assert "none" not in {m["name"] for m in rerank_registry.list_methods()}
    text = explain.rule_text(
        {
            "chunking_method": "recursive",
            "chunk_size": 512,
            "chunk_overlap": 50,
            "retrieval_strategy": "hybrid",
            "reranker": "none",
        }
    )
    assert text.endswith("with hybrid retrieval and no reranker.")


def test_a_suggestion_follows_its_own_embedding_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(catalogue, "sentence_transformers_installed", lambda: True)
    local = vocabulary.build(
        Settings(_env_file=None, llm_provider="fake", default_embedding_model="all-MiniLM-L6-v2")
    )
    text = "Plain words here. " * 30
    result = suggest.suggest(
        local,
        signals=profile_text(text)["content_signals"],
        metrics=profile_metrics([text]),
    )
    for item in (result["primary"], *result["alternatives"]):
        assert is_real_embedder(item["embedding_model"]) and item["reranker"] == "none"
    for alternative in result["alternatives"]:
        assert alternative["reasoning"].endswith(suggest.NOT_SUPPORTED_NOTE)
    assert {a["reranker"] for a in suggestion()["alternatives"]} == {"flashrank"}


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
    chunking = rec.stages["chunking"]
    assert (chunking.primary.id, chunking.primary.rule_id) == ("recursive", "default")
    skipped = next(s for s in chunking.skipped if s.id == "heading_based")
    assert skipped.status == "not_supported" and "modifier_complex_structure" in skipped.reason
    assert rec.as_dict()["warnings"] == []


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


# -- review A9 ------------------------------------------------------------------------------------


def test_reorderings_beside_no_reranker_are_called_optional() -> None:
    """A9: `none` is "no reranker", so what is listed with it must not read as a required step."""
    seen: set[str] = set()
    for kwargs in matrix():
        rec = run(**kwargs)
        stage = rec.stages["reranking"]
        if stage.primary.id != "none" or not stage.augmentations:
            continue
        for extra in stage.augmentations:
            seen.add(extra.id)
            text = " ".join(extra.reasons)
            assert "optional re-ordering" in text and "not measured" in text, (extra.id, text)
        listed = ", ".join(a.id for a in stage.augmentations)
        assert f"Reranking: no reranker; optional re-orderings, not measured: {listed}." in (
            rec.summary
        )
    assert seen == {"diversity", "lost_in_middle"}
    none = DEFAULT.get("reranking", "none")
    assert none is not None and "optional re-ordering" in none.description

    # after the hash embedder a reranker is picked, and these stay ordinary augmentations
    hashed = run(HASH_ONLY, {"heading_density": 0.05})
    assert all(
        "optional" not in " ".join(a.reasons) for a in hashed.stages["reranking"].augmentations
    )
    assert " with lost_in_middle, diversity." in hashed.summary


@pytest.mark.parametrize(
    ("signals", "metrics", "rule", "size"),
    [
        (
            {
                "total_words": 900,
                "table_ratio": 0.3,
                "avg_paragraph_sentences": 4,
                "avg_sentence_length": 18,
            },
            None,
            "tables",
            "800/100",
        ),
        (
            {"total_words": 900, "avg_paragraph_sentences": 4, "avg_sentence_length": 18},
            {"total_words": 900, "content_density": 3000},
            "modifier",
            "612/50",
        ),
        (
            {"total_words": 300, "avg_paragraph_sentences": 4, "avg_sentence_length": 18},
            {"total_words": 300},
            "modifier",
            "312/50",
        ),
    ],
    ids=["tables", "dense", "short"],
)
def test_a_size_change_that_is_not_applied_is_stated(
    signals: dict[str, float], metrics: dict[str, Any] | None, rule: str, size: str
) -> None:
    """A9: a rule that would only have changed the size left no trace."""
    primary = run(signals=signals, metrics=metrics).stages["chunking"].primary
    assert (primary.id, primary.params["chunk_size"], primary.params["overlap"]) == (
        "recursive", 512, 50,
    )  # fmt: skip
    text = " ".join(primary.reasons)
    suggested = "the tables rule" if rule == "tables" else "the size modifiers"
    assert f"{suggested} would have used {size}" in text, text
    assert "not applied" in text


def test_no_size_note_when_the_size_is_not_changed() -> None:
    signals = {"total_words": 900, "avg_paragraph_sentences": 4, "avg_sentence_length": 18}
    primary = run(signals=signals, metrics={"total_words": 900}).stages["chunking"].primary
    assert "would have used" not in " ".join(primary.reasons)


def test_the_default_confidence_does_not_say_that_no_rule_matched() -> None:
    """A9: a rule can match and be skipped, and the pick still has 0.5."""
    scale = run(signals=SIGNALS["headings"]).as_dict()["confidence"]["scale"]
    meaning = next(p["meaning"] for p in scale["points"] if p["value"] == 0.5)
    assert meaning == (
        "Default pick: no rule that the benchmark supports replaced the default, or a substitute "
        "was chosen."
    )
