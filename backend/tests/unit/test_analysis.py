"""Document-type classification, the profiler and the analysis report.

covers: F-ANL-03, F-ANL-05, F-SUG-01, F-SUG-02
"""

import json
from pathlib import Path

import pytest

from retrivex.analysis import classify as classify_mod
from retrivex.analysis import report
from retrivex.analysis.classify import NliUnavailable, classify
from retrivex.analysis.decision import ChunkingDecision
from retrivex.analysis.profile import MAX_PROFILE_CHARS, TextTooLarge, profile_text
from retrivex.analysis.signals import compute_signals
from retrivex.config import Settings
from retrivex.recommend import engine, vocabulary
from retrivex.schemas.analysis import CorpusAnalysis

RESUME = "Experience: ten years. Education: BSc. Skills: python. Projects: many. Resume of Jo.\n"
LEGAL = "This Agreement is hereby made. Jurisdiction: Delaware. Confidentiality applies.\n"
PLAIN = "The weather was mild and the walk along the river was pleasant for everyone.\n"


# -- classification -------------------------------------------------------------------------------


def test_resume_is_general_with_095() -> None:
    result = classify(RESUME)
    assert (result.doc_type, result.confidence, result.source) == ("general", 0.95, "keyword")


def test_legal_keywords() -> None:
    result = classify(LEGAL)
    assert (result.doc_type, result.confidence, result.rule) == ("legal", 0.9, "legal_keywords")


def test_keywords_match_whole_words_only() -> None:
    # "cv" inside "recovery", "audit" inside "auditing", "therapy" inside "chemotherapy"
    text = "Recovery of the dvc cvs. Auditing the books. Chemotherapy and psychotherapy notes.\n"
    result = classify(text)
    assert result.doc_type == "general"
    assert result.source == "default"


def test_financial_and_support_rules() -> None:
    assert (
        classify("The balance sheet and cash flow for the fiscal year.\n").doc_type == "financial"
    )
    support = classify("Frequently asked questions. Troubleshooting steps: how do I reset?\n")
    assert (support.doc_type, support.confidence) == ("support", 0.85)


def test_medical_and_academic_scorer() -> None:
    med = classify("The patient received treatment after the diagnosis at the hospital.\n")
    assert (med.doc_type, med.source) == ("medical", "signals")
    acad = classify("Abstract. The methodology tests a hypothesis (Smith et al., doi:1).\n")
    assert acad.doc_type == "academic"


def test_code_needs_three_patterns_or_a_high_ratio() -> None:
    two = (
        "import os\n\ndef run(x):\n    pass\n\nThis is a long note about the project plan today.\n"
        * 1
    )
    # Two patterns in a prose-heavy text stay general.
    prose = (PLAIN * 12) + two
    assert classify(prose).doc_type != "code"
    code = (
        "import os\nfrom a import b\n\ndef run(x):\n    return os.getcwd()\n\nclass A:\n    pass\n"
    )
    assert classify(code).doc_type == "code"


def test_empty_text_is_general_default() -> None:
    result = classify("   \n")
    assert (result.doc_type, result.confidence, result.rule) == ("general", 0.5, "empty_text")


def test_nli_is_off_by_default_and_reports_unavailability(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(text: str) -> tuple[str, float]:
        raise NliUnavailable("the NLI model could not be loaded (ImportError)")

    monkeypatch.setattr(classify_mod, "nli_classify", boom)
    assert classify(PLAIN).nli_error is None  # never called when disabled
    result = classify(PLAIN, enable_nli=True)
    assert result.doc_type == "general"
    assert result.confidence == 0.5
    assert "could not be loaded" in (result.nli_error or "")


def test_nli_result_is_used_when_available(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(classify_mod, "nli_classify", lambda text: ("medical", 0.88))
    result = classify(PLAIN, enable_nli=True)
    assert (result.doc_type, result.confidence, result.source) == ("medical", 0.88, "nli")
    # tier 1 still wins first
    assert classify(LEGAL, enable_nli=True).source == "keyword"


# -- profiler -------------------------------------------------------------------------------------


def test_profile_spec_example() -> None:
    p = profile_text("Hello world. Hello again.")
    assert p["total_words"] == 4
    assert p["avg_sentence_length"] == 2.0
    assert p["vocabulary_diversity"] == 0.75


def test_profile_empty_text() -> None:
    p = profile_text("")
    assert (p["total_words"], p["vocabulary_diversity"], p["total_paragraphs"]) == (0, 0.0, 1)
    assert (p["doc_type"], p["content_density"], p["top_topics"]) == ("general", 0.0, [])


def test_profile_repetition() -> None:
    assert profile_text("The cat sat on the mat. " * 20)["repetition_score"] > 0.9
    assert profile_text("one two three four")["repetition_score"] == 0.0


def test_profile_structure_counts() -> None:
    text = (
        "# A\n\n## B\n\n### C\n\n#### D\n\n| a | b |\n| - | - |\n\ntext\n\n| c | d |\n\n"
        "- one\n- two\n\n```\ncode\n```\n"
    )
    p = profile_text(text)
    assert p["heading_count"] == 4
    assert p["table_count"] == 2
    assert p["list_count"] == 1
    assert p["code_block_count"] == 1
    assert p["has_complex_structure"] is True  # 2 tables + 4 headings > 5


def test_profile_language_complexity_and_topics() -> None:
    simple = profile_text("Go now. Run fast. Stop here.")
    assert simple["language_complexity"] == "simple"
    long_sentence = " ".join(["indexing"] * 30) + "."
    assert profile_text(long_sentence)["language_complexity"] == "complex"
    topics = profile_text("indexing indexing retrieval the and 2024 2024 2024 retrieval indexing")
    assert topics["top_topics"] == ["indexing", "retrieval"]


def test_profile_doc_type_resolution() -> None:
    caller = profile_text(PLAIN, "notes")
    assert (caller["doc_type"], caller["doc_type_source"], caller["doc_type_confidence"]) == (
        "notes", "caller", None,
    )  # fmt: skip
    medical = profile_text("patient diagnosis treatment follow up")
    assert medical["doc_type"] == "medical"
    assert medical["doc_type_confidence"] is not None
    assert profile_text("Frequently asked questions and troubleshooting.")["doc_type"] == "support"
    assert profile_text("psychotherapy chemotherapy and therapist notes")["doc_type"] == "general"


def test_profile_rejects_oversized_text() -> None:
    with pytest.raises(TextTooLarge):
        profile_text("x" * (MAX_PROFILE_CHARS + 1))


# -- report ---------------------------------------------------------------------------------------

MODEL = "retrivex-hash-384"
VOCAB = vocabulary.build(Settings(_env_file=None, llm_provider="fake"))


def sources() -> list[report.Source]:
    return [
        report.Source("a.md", "# Guide\n\n" + "A sentence about the system. " * 20),
        report.Source(
            "b.py", "import os\nfrom a import b\n\ndef run(x):\n    return os.getcwd()\n"
        ),
    ]


def test_single_file_result_shape() -> None:
    result = report.analyze_text("a.md", sources()[0].text, vocabulary=VOCAB)
    for key in (
        "document_type", "confidence_score", "reasoning", "recommended_config",
        "content_signals", "structure", "density", "pipeline_recommendation",
    ):  # fmt: skip
        assert result[key] is not None
    assert len(result["content_signals"]) == 20
    assert result["recommended_config"]["embedding_model"] == MODEL
    assert result["structure"]["has_headings"] is True
    rec = result["pipeline_recommendation"]  # the recommender's output, not a placeholder
    assert rec["status"] == "ok"
    assert set(rec["stages"]) == {"chunking", "retrieval", "reranking", "embedding"}
    assert (
        rec["stages"]["chunking"]["primary"]["rule_id"] == result["recommended_config"]["rule_id"]
    )
    assert rec["why_not"]


def test_corpus_uses_real_size_priority_and_budget() -> None:
    result = report.analyze_corpus(
        sources(), vocabulary=VOCAB, file_count=300, priority="cost", budget="free"
    )
    rec = result["pipeline_recommendation"]
    assert (result["corpus_size"], rec["corpus_size"]) == ("medium", "medium")
    assert (rec["priority"], rec["budget"], rec["file_count"]) == ("cost", "free", 300)
    assert result["status"] == "ok"
    assert result["analyzed_count"] == 2


def test_corpus_merge_is_reproducible() -> None:
    first = report.analyze_corpus(sources(), vocabulary=VOCAB)
    again = report.analyze_corpus(sources(), vocabulary=VOCAB)
    assert first["content_signals"] == again["content_signals"]
    assert first["corpus_fingerprint"] == again["corpus_fingerprint"]


def test_failed_files_are_explicit() -> None:
    mixed = [*sources(), report.Source("scan.pdf", error="The PDF has no text layer")]
    result = report.analyze_corpus(mixed, vocabulary=VOCAB)
    assert result["status"] == "partial"
    assert result["failed_count"] == 1
    failed = [f for f in result["files"] if f["status"] == "failed"]
    assert failed[0]["error"] == "The PDF has no text layer"


def test_all_files_failed_is_failed() -> None:
    result = report.analyze_corpus(
        [report.Source("a.pdf", error="encrypted"), report.Source("b.txt", text="  ")],
        vocabulary=VOCAB,
    )
    assert result["status"] == "failed"
    assert result["document_type"] is None
    assert result["content_signals"] == {}
    assert result["files"][1]["error"] == report.NO_TEXT_MESSAGE


def test_recommender_failure_does_not_fail_the_analysis(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(self: ChunkingDecision) -> dict[str, object]:
        raise ValueError("boom")

    monkeypatch.setattr(ChunkingDecision, "as_dict", broken)
    result = report.analyze_text("a.md", sources()[0].text, vocabulary=VOCAB)
    assert result["pipeline_recommendation"]["status"] == "failed"
    assert result["document_type"] is not None
    assert compute_signals("x")  # unaffected


@pytest.mark.parametrize("error", [LookupError, ValueError])
def test_engine_failure_is_reported_per_file_and_for_the_corpus(
    monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise error("boom")

    monkeypatch.setattr(engine, "recommend", broken)
    result = report.analyze_corpus(sources(), vocabulary=VOCAB)
    assert result["status"] == "ok"
    assert result["pipeline_recommendation"]["status"] == "failed"
    assert [f["pipeline_recommendation"]["status"] for f in result["files"]] == ["failed", "failed"]


# -- one chunk size and compact corpus files (P28a) ----------------------------------------------

CORPUS = Path(__file__).resolve().parents[3] / "samples" / "corpus"


def sample_sources() -> list[report.Source]:
    return [
        report.Source(p.name, p.read_text(encoding="utf-8"))
        for p in sorted(CORPUS.iterdir())
        if p.suffix in (".md", ".txt", ".py", ".ts")
    ]


def assert_names_the_primaries(result: dict[str, object], rec: dict[str, object]) -> None:
    config = result["recommended_config"]
    chunking = rec["stages"]["chunking"]["primary"]  # type: ignore[index]
    assert (config["chunking_method"], config["chunk_size"], config["chunk_overlap"]) == (  # type: ignore[index]
        chunking["params"]["method"],
        chunking["params"]["chunk_size"],
        chunking["params"]["overlap"],
    )
    assert config["embedding_model"] == rec["stages"]["embedding"]["primary"]["id"]  # type: ignore[index]
    assert (config["confidence"], config["rule_id"]) == (  # type: ignore[index]
        chunking["confidence"],
        chunking["rule_id"],
    )
    assert result["reasoning"] == " ".join(chunking["reasons"])


def test_recommended_config_is_the_recommenders_primary_on_every_sample_file() -> None:
    files = sample_sources()
    assert len(files) == 7
    for source in files:
        result = report.analyze_text(source.name, source.text, vocabulary=VOCAB)
        assert_names_the_primaries(result, result["pipeline_recommendation"])
        assert (
            result["choices"]["chunking"]["chunk_size"]
            == (result["recommended_config"]["chunk_size"])
        )


def test_corpus_files_are_compact_and_the_corpus_keeps_the_full_recommendation() -> None:
    result = report.analyze_corpus(sample_sources(), vocabulary=VOCAB)
    for f in result["files"]:
        assert len(json.dumps(f)) < 4096
        assert "profile_metrics" not in f
        assert set(f["pipeline_recommendation"]) == {"status", "error", "confidence"}
        assert f["choices"]["chunking"]["method"] == f["recommended_config"]["chunking_method"]
    rec = result["pipeline_recommendation"]
    assert rec["stages"] and rec["why_not"]
    assert result["profile_metrics"]
    assert_names_the_primaries(result, rec)
    # The typed response keeps every key of the recommendation.
    out = CorpusAnalysis.model_validate(result).model_dump()
    assert out["pipeline_recommendation"] == rec
    assert out["choices"] == result["choices"]
    assert [f["pipeline_recommendation"] for f in out["files"]] == [
        f["pipeline_recommendation"] for f in result["files"]
    ]


def test_the_plain_decision_is_used_only_when_the_recommendation_failed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise ValueError("boom")

    monkeypatch.setattr(engine, "recommend", broken)
    result = report.analyze_corpus(sample_sources()[:2], vocabulary=VOCAB)
    for one in (result, *result["files"]):
        assert one["choices"] is None
        assert one["recommended_config"]["embedding_model"] == MODEL
        assert one["recommended_config"]["rule_id"] != "default"
        assert one["reasoning"]
    assert CorpusAnalysis.model_validate(result).files[0].pipeline_recommendation is not None
