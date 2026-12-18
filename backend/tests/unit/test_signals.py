"""The 20 content signals and the shared line rules.

covers: F-ANL-02
"""

from pathlib import Path

import pytest

from retrivex.analysis.signals import (
    SIGNAL_KEYS,
    code_line_mask,
    compute_signals,
    is_caps_heading,
    is_table_row,
    merge_signals,
)
from retrivex.ingest.extraction import extract_file
from retrivex.ingest.validation import detect_file_type

CORPUS = Path(__file__).resolve().parents[3] / "samples" / "corpus"


def corpus_text(name: str) -> str:
    return extract_file(CORPUS / name, detect_file_type(name), name).text


def test_exactly_the_twenty_keys_with_rounding() -> None:
    signals = compute_signals("# Title\n\nSome words here. And more words follow in this line!\n")
    assert tuple(signals) == SIGNAL_KEYS
    assert len(signals) == 20
    for key in ("avg_sentence_length", "avg_paragraph_sentences"):
        assert round(signals[key], 1) == signals[key]
    for key in ("heading_density", "vocabulary_diversity"):
        assert round(signals[key], 4) == signals[key]


def test_empty_text() -> None:
    signals = compute_signals("")
    assert signals["total_lines"] == 1
    assert signals["total_paragraphs"] == 1
    assert signals["total_words"] == 0
    assert all(v == 0 for k, v in signals.items() if k not in ("total_lines", "total_paragraphs"))


def test_prose_with_parentheses_is_not_code() -> None:
    text = "The quarterly report (see the appendix) shows growth (up 5 percent) in every region.\n"
    assert compute_signals(text)["code_ratio"] == 0.0


def test_real_code_is_code() -> None:
    text = (
        "import os\n\ndef run(path):\n    if os.path.exists(path):\n"
        "        return True\n    return False\n"
    )
    assert compute_signals(text)["code_ratio"] > 0.3


def test_fenced_block_counts_as_code() -> None:
    mask = code_line_mask(["Intro text", "```", "x", "```", "after"])
    assert mask == [False, True, True, True, False]


def test_prose_starting_with_a_keyword_is_not_code() -> None:
    lines = ["If you are unsure, ask the team.", "For example, import data from a file."]
    assert code_line_mask(lines) == [False, False]


def test_dates_and_ranges_are_not_formulas() -> None:
    text = "The study ran from 2019-2020 and covered pages 10-20 of the 2021/2022 report.\n"
    assert compute_signals(text)["formula_ratio"] == 0.0


@pytest.mark.parametrize("line", ["E = mc^2", "Let $x^2 + 1$ be given.", "2 + 2 = 4", "y = 2x + 1"])
def test_formulas_are_detected(line: str) -> None:
    assert compute_signals(line + "\n")["formula_ratio"] == 1.0


def test_decimal_does_not_split_a_sentence() -> None:
    signals = compute_signals("The rate is 3.5% today. Next sentence.\n")
    assert signals["avg_sentence_length"] == 3.5  # 7 words over 2 sentences


def test_heading_depth() -> None:
    assert compute_signals("# A\n\ntext\n\n## B\n\ntext\n\n### C\n\ntext\n")["heading_depth"] == 3
    assert compute_signals("# Title\n\ntext\n")["heading_depth"] == 1


def test_one_heading_rule() -> None:
    assert is_caps_heading("RETENTION SCHEDULE")
    assert is_caps_heading("1. SCOPE")
    assert not is_caps_heading("OK")  # shorter than 3 letters
    assert not is_caps_heading("MAX_RETRIES = 3")
    assert compute_signals("SCOPE AND PURPOSE\n\ntext here\n")["heading_depth"] == 1
    # `#` needs whitespace after it, so a shell comment or include is not a heading
    assert compute_signals("#include <stdio.h>\n")["heading_density"] == 0.0


def test_hash_comments_in_code_are_not_headings() -> None:
    text = "# set up\nimport os\n\n# run\ndef run():\n    return os.getcwd()\n"
    assert compute_signals(text)["heading_density"] == 0.0


def test_tables() -> None:
    assert is_table_row("| a | b |")
    assert is_table_row("a | b | c")
    assert not is_table_row("if a || b:")
    assert not is_table_row("one | pipe")


def test_phrase_signals_use_whole_words() -> None:
    text = "See section 4 for details.\nIs it ready?\nA vs B because of C.\nThus it holds.\n"
    signals = compute_signals(text)
    assert signals["cross_ref_ratio"] == 0.25
    assert signals["question_density"] == 0.25
    assert signals["comparison_patterns"] == 0.25
    assert signals["causal_chains"] == 0.5
    # "thus" inside another word does not count
    assert compute_signals("The pathus path.\n")["causal_chains"] == 0.0


def test_named_entities_and_diversity() -> None:
    signals = compute_signals("We met in New York with Jane Doe today.\n")
    assert signals["named_entity_density"] > 0
    assert 0 < signals["vocabulary_diversity"] <= 1


def test_merge_is_weighted_and_reproducible() -> None:
    a = compute_signals("# Head\n\nOne short line.\n")
    b = compute_signals("plain words " * 50)
    merged = merge_signals([a, b])
    assert merged == merge_signals([a, b])
    assert merged["total_words"] == a["total_words"] + b["total_words"]
    assert merged["heading_depth"] == 1
    low, high = sorted([a["heading_density"], b["heading_density"]])
    assert low <= merged["heading_density"] <= high
    assert merge_signals([]) == compute_signals("")


def test_sample_corpus_signals() -> None:
    pdf = compute_signals(corpus_text("incident_report.pdf"))
    assert pdf["code_ratio"] < 0.3
    assert compute_signals(corpus_text("retry_utils.py"))["code_ratio"] > 0.3
    assert compute_signals(corpus_text("rate_limiter.ts"))["code_ratio"] > 0.3
    assert compute_signals(corpus_text("acme_vector_store_guide.md"))["heading_depth"] == 3
