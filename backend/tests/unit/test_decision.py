"""The one chunking decision function.

covers: F-ANL-04, F-REC-01
"""

from pathlib import Path

import pytest

from retrivex.analysis.decision import (
    FORMULA_NOTE,
    ChunkingDecision,
    corpus_size_band,
    decide_chunking,
)
from retrivex.analysis.signals import compute_signals
from retrivex.chunking import ChunkConfig, implemented_methods
from retrivex.ingest.extraction import extract_file
from retrivex.ingest.validation import detect_file_type

CORPUS = Path(__file__).resolve().parents[3] / "samples" / "corpus"


def decision_for(name: str) -> ChunkingDecision:
    text = extract_file(CORPUS / name, detect_file_type(name), name).text
    return decide_chunking(compute_signals(text))


def test_code_heavy() -> None:
    d = decide_chunking({"code_ratio": 0.35})
    assert (d.method, d.chunk_size, d.overlap, d.rule_id) == ("code_aware", 400, 0, "code_heavy")


def test_long_sentences_go_semantic() -> None:
    d = decide_chunking({"avg_sentence_length": 30})
    assert (d.method, d.chunk_size, d.overlap) == ("semantic", 400, 80)


def test_empty_signals_are_insufficient_text() -> None:
    for signals in ({}, compute_signals("")):
        d = decide_chunking(signals)
        assert (d.method, d.chunk_size, d.overlap) == ("recursive", 512, 50)
        assert d.rule_id == "insufficient_text"
        assert "default recursive 512/50" in d.reasoning


def test_tables_rule() -> None:
    signals = {"table_ratio": 0.15, "avg_sentence_length": 20, "avg_paragraph_sentences": 4}
    d = decide_chunking(signals)
    assert (d.method, d.chunk_size, d.overlap) == ("recursive", 800, 100)


def test_formula_sentence_is_appended() -> None:
    d = decide_chunking({"formula_ratio": 0.02, "avg_sentence_length": 20, "total_words": 100})
    assert FORMULA_NOTE in d.reasons
    assert FORMULA_NOTE not in decide_chunking({"formula_ratio": 0.005, "total_words": 9}).reasons


def test_rule_order_matches_the_spec_table() -> None:
    assert decide_chunking({"heading_depth": 3, "avg_paragraph_sentences": 4}).rule_id == (
        "hierarchical_headings"
    )
    assert decide_chunking({"heading_density": 0.04, "avg_paragraph_sentences": 2.5}).rule_id == (
        "headings"
    )
    assert decide_chunking({"question_density": 0.06}).rule_id == "questions"
    assert decide_chunking({"avg_sentence_length": 10, "avg_paragraph_sentences": 1}).rule_id == (
        "short_text"
    )
    assert decide_chunking({"avg_sentence_length": 20, "avg_paragraph_sentences": 4}).rule_id == (
        "default"
    )


def test_support_documents_have_their_own_rule() -> None:
    d = decide_chunking({"avg_sentence_length": 12, "total_words": 400}, doc_type="support")
    assert d.rule_id == "support_qa"
    assert d.method == "paragraph"


@pytest.mark.parametrize(
    "signals",
    [
        {},
        {"code_ratio": 0.9},
        {"heading_depth": 4, "avg_paragraph_sentences": 5},
        {"heading_density": 0.2, "avg_paragraph_sentences": 3},
        {"question_density": 0.5},
        {"avg_sentence_length": 40},
        {"avg_sentence_length": 5, "avg_paragraph_sentences": 1},
        {"table_ratio": 0.5, "avg_sentence_length": 20, "avg_paragraph_sentences": 4},
        {"avg_sentence_length": 20, "avg_paragraph_sentences": 4},
    ],
)
def test_every_decision_is_executable(signals: dict[str, float]) -> None:
    for doc_type in (None, "support"):
        d = decide_chunking(signals, doc_type=doc_type)
        assert d.method in implemented_methods()
        config = ChunkConfig(method=d.method, chunk_size=d.chunk_size, overlap=d.overlap)
        assert config.overlap < config.chunk_size
        assert 0.0 <= d.confidence <= 1.0


def test_confidence_grows_with_the_margin() -> None:
    near = decide_chunking({"code_ratio": 0.31})
    far = decide_chunking({"code_ratio": 0.9})
    assert near.confidence < far.confidence <= 0.95


def test_corpus_size_bands() -> None:
    assert [corpus_size_band(n) for n in (1, 99, 100, 300, 999, 1000)] == [
        "small", "small", "medium", "medium", "medium", "large",
    ]  # fmt: skip
    assert decide_chunking({"code_ratio": 0.5}, corpus_size="medium").corpus_size == "medium"


def test_sample_corpus_decisions() -> None:
    assert decision_for("incident_report.pdf").method != "code_aware"
    assert decision_for("retry_utils.py").method == "code_aware"
    assert decision_for("rate_limiter.ts").method == "code_aware"
    assert decision_for("acme_vector_store_guide.md").method == "heading_based"
    for path in sorted(CORPUS.iterdir()):
        if path.suffix != ".json":
            assert decision_for(path.name).method in implemented_methods()
