"""Golden set: evidence resolution, span-based relevance and the committed sample corpus.

covers: X-BEN-01
"""

import json
from pathlib import Path
from typing import Any

import pytest

from retrivex.bench.golden import (
    MIN_EVIDENCE_CHARS,
    ChunkRange,
    GoldenError,
    GoldenItem,
    Span,
    corpus_groups,
    dump_jsonl,
    is_relevant,
    load_corpus_texts,
    load_golden,
    normalize_with_map,
    parse_jsonl,
    resolve_item,
    resolve_items,
    resolve_quote,
)

ROOT = Path(__file__).resolve().parents[3]
CORPUS = ROOT / "samples" / "corpus"
GOLDEN = ROOT / "samples" / "golden" / "acme.jsonl"


@pytest.fixture(scope="module")
def texts() -> dict[str, str]:
    return load_corpus_texts(CORPUS)


# -- matching ----------------------------------------------------


def test_normalize_collapses_whitespace_and_maps_offsets() -> None:
    text = "  alpha \n\n beta\t gamma  "
    normalized, offsets = normalize_with_map(text)
    assert normalized == "alpha beta gamma"
    assert len(offsets) == len(normalized)
    for i, char in enumerate(normalized):
        if char != " ":
            assert text[offsets[i]] == char


def test_resolve_quote_spans_the_original_text_over_line_breaks() -> None:
    text = "Intro.\nThe quick brown\n  fox   jumps over\nthe lazy dog. End."
    span = resolve_quote(text, "quick brown fox jumps over the lazy dog.", doc="d")
    assert span is not None
    assert text[span.start : span.end] == "quick brown\n  fox   jumps over\nthe lazy dog."
    assert span.doc == "d"


def test_resolve_quote_returns_none_when_absent_or_blank() -> None:
    assert resolve_quote("some text here", "not present at all") is None
    assert resolve_quote("some text here", "   ") is None


def test_resolve_item_reports_missing_quotes_and_unanswerable_has_no_spans() -> None:
    item = GoldenItem(
        id="a",
        group="g",
        question="q?",
        evidence=["this quote does exist in text", "this one is not in the text at all"],
        doc="d.txt",
    )
    done, missing = resolve_item(item, {"d.txt": "xx this quote does exist in text yy"})
    assert missing == [1]
    assert len(done.spans) == 1
    blank = GoldenItem(id="b", group="g", question="q?")
    assert resolve_item(blank, {}) == (blank, [])
    unknown_doc, missing = resolve_item(item, {})
    assert missing == [0, 1] and unknown_doc.spans == []


def test_item_validation() -> None:
    with pytest.raises(ValueError, match="at least"):
        GoldenItem(id="a", group="g", question="q", evidence=["too short"], doc="d")
    with pytest.raises(ValueError, match="doc"):
        GoldenItem(id="a", group="g", question="q", evidence=["x" * MIN_EVIDENCE_CHARS])


# -- relevance (>= 50% of the span) ----------------------------------------------------


def test_relevance_is_half_of_the_span() -> None:
    span = Span(doc="d", start=100, end=200)  # length 100
    assert is_relevant(ChunkRange("d", 150, 400), [span])  # overlap 50 = exactly half
    assert not is_relevant(ChunkRange("d", 151, 400), [span])  # overlap 49
    assert is_relevant(ChunkRange("d", 0, 120), [Span(doc="d", start=100, end=140)])  # 20 of 40
    assert is_relevant(ChunkRange("d", 90, 210), [span])  # whole span inside the chunk


def test_relevance_needs_the_same_document_and_some_span() -> None:
    span = Span(doc="d", start=0, end=50)
    assert not is_relevant(ChunkRange("other", 0, 50), [span])
    assert not is_relevant(ChunkRange("d", 0, 50), [])  # unanswerable: nothing is relevant
    other = Span(doc="d", start=500, end=520)
    assert is_relevant(ChunkRange("d", 495, 600), [span, other])  # any span is enough


def test_small_and_large_chunks_compare_fairly() -> None:
    span = Span(doc="d", start=1000, end=1100)
    big = ChunkRange("d", 0, 4000)
    exact = ChunkRange("d", 1000, 1100)
    half = ChunkRange("d", 1000, 1049)
    assert is_relevant(big, [span]) and is_relevant(exact, [span])
    assert not is_relevant(half, [span])


# -- JSONL ----------------------------------------------------


def test_parse_jsonl_round_trip_and_errors() -> None:
    items = load_golden(GOLDEN)
    again = parse_jsonl(dump_jsonl(items))
    assert [i.model_dump() for i in again] == [i.model_dump() for i in items]
    line = json.dumps({"id": "x", "group": "g", "question": "q"})
    assert parse_jsonl(f"\n{line}\n\n")[0].source == "curated"
    with pytest.raises(GoldenError, match="line 2: not valid JSON"):
        parse_jsonl(f"{line}\nnot json")
    with pytest.raises(GoldenError, match="line 1: invalid item"):
        parse_jsonl('{"id": "x"}')
    with pytest.raises(GoldenError, match="duplicate id"):
        parse_jsonl(f"{line}\n{line}")
    with pytest.raises(GoldenError, match="expected a JSON object"):
        parse_jsonl("[1]")


# -- the committed sample corpus and golden set ----------------------------------------------------


def test_every_evidence_quote_resolves_in_the_extracted_text(texts: dict[str, str]) -> None:
    items = load_golden(GOLDEN)
    resolution = resolve_items(items, texts)
    assert resolution.unresolved == []
    for item in resolution.items:
        assert len(item.spans) == len(item.evidence)
        for quote, span in zip(item.evidence, item.spans, strict=True):
            extracted = texts[item.doc or ""][span.start : span.end]
            assert normalize_with_map(extracted)[0] == normalize_with_map(quote)[0]


def test_golden_set_shape() -> None:
    items = load_golden(GOLDEN)
    assert len(items) >= 60
    assert len({i.id for i in items}) == len(items)
    assert all(i.source == "curated" for i in items)
    kinds = {i.kind for i in items}
    assert {"lookup", "multi_sentence", "table", "code", "cross_section", "unanswerable"} <= kinds
    unanswerable = [i for i in items if not i.evidence]
    assert len(unanswerable) >= 5
    assert all(i.kind == "unanswerable" and i.doc is None for i in unanswerable)
    assert all(len(q) >= MIN_EVIDENCE_CHARS for i in items for q in i.evidence)
    groups = corpus_groups(CORPUS)
    assert {i.group for i in items} == set(groups.values())
    for item in items:
        if item.doc:  # an item's group is the group of its document
            assert groups[item.doc] == item.group


def test_corpus_manifest_matches_the_files(texts: dict[str, str]) -> None:
    groups = corpus_groups(CORPUS)
    on_disk = {p.name for p in CORPUS.iterdir() if p.name != "manifest.json"}
    assert on_disk == set(groups)
    assert set(groups.values()) == {"technical", "code", "policy", "support"}
    assert len(groups) >= 9
    total = sum(len(t) for t in texts.values())
    assert 15_000 <= total <= 40_000
    assert all(len(t) > 500 for t in texts.values())


# -- review F4 ---------------------------------------------------------------------------------

ITEM = {
    "id": "q1",
    "group": "technical",
    "question": "Which port does the server use?",
    "answer": "7420",
    "evidence": ["The server listens on port 7420 by default"],
    "doc": "guide.md",
    "kind": "lookup",
}


@pytest.mark.parametrize("separator", ["\u2028", "\u2029", "\u0085"])
def test_a_line_separator_inside_a_text_does_not_cut_the_line(separator: str) -> None:
    item = GoldenItem.model_validate({**ITEM, "question": f"a{separator}b"})
    dumped = dump_jsonl([item, item.model_copy(update={"id": "q2"})])
    assert [i.question for i in parse_jsonl(dumped)] == [f"a{separator}b"] * 2


def test_crlf_lines_still_parse() -> None:
    lines = [json.dumps(ITEM), "", json.dumps({**ITEM, "id": "q2"}), ""]
    items = parse_jsonl("\r\n".join(lines))
    assert [(i.id, i.kind) for i in items] == [("q1", "lookup"), ("q2", "lookup")]


def test_every_committed_golden_file_parses_to_the_same_items() -> None:
    """The reference is the old line splitting, one line at a time."""
    files = sorted((ROOT / "samples").rglob("*.jsonl"))
    assert GOLDEN in files and len(files) >= 3
    for path in files:
        text = path.read_text(encoding="utf-8")
        reference = [
            GoldenItem.model_validate({"source": "curated", **json.loads(line)})
            for line in text.splitlines()
            if line.strip()
        ]
        assert reference and parse_jsonl(text) == reference, path.name


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("id", "q\x00"),
        ("group", "g\x00"),
        ("question", "a\x00b"),
        ("answer", "\x00"),
        ("evidence", ["The server listens on port\x00 7420 by default"]),
        ("doc", "guide\x00.md"),
        ("kind", "lookup\x00"),
        ("spans", [{"doc": "guide\x00.md", "start": 0, "end": 4}]),
    ],
)
def test_a_nul_character_is_refused_and_the_line_and_field_named(field: str, value: Any) -> None:
    content = json.dumps(ITEM) + "\n" + json.dumps({**ITEM, "id": "q2", field: value})
    with pytest.raises(GoldenError, match=rf"line 2: invalid item \({field}"):
        parse_jsonl(content)
