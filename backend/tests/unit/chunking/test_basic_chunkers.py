"""Registry, config validation and the four basic chunkers.

covers: F-CHK-01, F-CHK-03, F-CHK-04, F-CHK-05, F-CHK-06
"""

import itertools

import httpx
import pytest
from pydantic import ValidationError

from retrivex.chunking import (
    ChunkConfig,
    ChunkingMethodUnavailable,
    UnknownChunkingMethod,
    chunk_text,
    get_spec,
    implemented_methods,
    list_specs,
    method_names,
)
from retrivex.chunking.text_utils import sentence_spans
from retrivex.errors import install_error_handlers


def cfg(method: str, size: int = 512, overlap: int = 50) -> ChunkConfig:
    return ChunkConfig(method=method, chunk_size=size, overlap=overlap)


# ---- F-CHK-01: parameters, validation and dispatch -------------------------------------------


def test_defaults() -> None:
    c = ChunkConfig()
    assert (c.chunk_size, c.overlap) == (512, 50)


@pytest.mark.parametrize("size", [32, 64, 512])
def test_overlap_equal_to_size_is_rejected(size: int) -> None:
    with pytest.raises(ValidationError, match="at most half of chunk_size"):
        ChunkConfig(method="fixed", chunk_size=size, overlap=size)
    with pytest.raises(ValidationError):
        ChunkConfig(method="fixed", chunk_size=size, overlap=size + 5)


@pytest.mark.parametrize("method", ["fixed", "sentence", "paragraph", "recursive"])
@pytest.mark.parametrize("size", [32, 100])
def test_largest_allowed_overlap_terminates(method: str, size: int) -> None:
    source = "word " * 400 + "A sentence. " * 50 + "\n\n" + "y" * 500
    chunks = chunk_text(source, cfg(method, size, size // 2))
    assert chunks
    assert all(len(c.text) <= size for c in chunks)
    assert chunks[-1].end_char == len(source.rstrip())


def test_size_bounds() -> None:
    for bad in (31, 8193):
        with pytest.raises(ValidationError):
            ChunkConfig(chunk_size=bad, overlap=0)
    with pytest.raises(ValidationError):
        ChunkConfig(overlap=-1)
    with pytest.raises(ValidationError):
        ChunkConfig(unknown_param=1)  # type: ignore[call-arg]


def test_registry_name_set() -> None:
    assert method_names() == [
        "fixed",
        "sentence",
        "paragraph",
        "recursive",
        "heading_based",
        "code_aware",
        "sentence_window",
        "semantic",
        "contextual",
    ]
    assert "agentic" not in method_names()
    assert set(implemented_methods()) >= {"fixed", "sentence", "paragraph", "recursive"}
    for spec in list_specs():
        assert spec.description and isinstance(spec.params, tuple)
    assert get_spec("semantic").needs_embedder
    assert get_spec("contextual").needs_llm
    assert get_spec("fixed").size_controlled
    assert not get_spec("fixed").needs_embedder and not get_spec("fixed").needs_llm


def test_unknown_method() -> None:
    with pytest.raises(UnknownChunkingMethod, match="Unknown chunking method: agentic"):
        chunk_text("hello world", cfg("agentic"))


def test_known_but_unimplemented_method_is_explicit(monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace

    from retrivex.chunking import registry

    # All 9 strategies are implemented since P08; simulate a registered name without one.
    monkeypatch.setitem(registry._SPECS, "semantic", replace(get_spec("semantic"), fn=None))
    assert "semantic" not in implemented_methods()
    with pytest.raises(ChunkingMethodUnavailable):
        chunk_text("hello world", cfg("semantic"))


async def test_unknown_method_maps_to_400() -> None:
    from fastapi import FastAPI

    app = FastAPI()
    install_error_handlers(app)

    @app.get("/chunk")
    async def chunk() -> None:
        chunk_text("hello world", cfg("nope"))

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        resp = await http.get("/chunk")
    assert resp.status_code == 400
    body = resp.json()["error"]
    assert body["code"] == "BAD_REQUEST"
    assert body["message"] == "Unknown chunking method: nope"


# ---- F-CHK-03: fixed -------------------------------------------------------------------------


def test_fixed_window_starts() -> None:
    source = "".join(chr(ord("a") + i % 26) for i in range(100))
    config = ChunkConfig(method="fixed", chunk_size=32, overlap=10)
    starts = [c.start_char for c in chunk_text(source, config)]
    assert starts == [0, 22, 44, 66, 88]
    chunks = chunk_text(source, config)
    assert chunks[0].end_char == 32 and chunks[-1].end_char == 100


def test_fixed_matches_spec_example_shape() -> None:
    # Spec example (100 chars, 30/10 -> 0,20,40,60,80) uses a size below our 32 minimum, so the
    # same shape is checked at 40/10: step 30.
    source = "z" * 100
    starts = [c.start_char for c in chunk_text(source, cfg("fixed", 40, 10))]
    assert starts == [0, 30, 60]
    last = chunk_text(source, cfg("fixed", 40, 10))[-1]
    assert last.end_char == 100


def test_fixed_without_separators_makes_hard_windows() -> None:
    chunks = chunk_text("q" * 100, cfg("fixed", 32, 0))
    assert [len(c.text) for c in chunks] == [32, 32, 32, 4]


# ---- F-CHK-04: sentence ----------------------------------------------------------------------


def test_sentence_packs_three_sentences_into_one_chunk() -> None:
    source = "First one. Second one! Third one?"
    chunks = chunk_text(source, cfg("sentence", 100, 0))
    assert len(chunks) == 1
    assert chunks[0].text == source
    assert chunks[0].metadata["sentences"] == 3


def test_sentence_long_sentence_is_hard_split_within_limit() -> None:
    source = ("word " * 100).strip() + "."
    chunks = chunk_text(source, cfg("sentence", 64, 0))
    assert len(chunks) > 1
    assert all(len(c.text) <= 64 for c in chunks)
    assert chunks[0].start_char == 0
    assert chunks[-1].end_char == len(source)
    assert all(c.text[0] != " " for c in chunks)


def test_sentence_overlap_snaps_to_word_boundary() -> None:
    source = " ".join(f"Sentence number {i} is here." for i in range(20))
    chunks = chunk_text(source, cfg("sentence", 100, 30))
    for prev, nxt in itertools.pairwise(chunks):
        assert nxt.start_char < prev.end_char, "chunks must overlap"
        assert source[nxt.start_char - 1] == " ", "overlap starts at a word boundary"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Dr. Smith went home. He slept.", ["Dr. Smith went home.", "He slept."]),
        ("It costs 3.14 dollars. Cheap!", ["It costs 3.14 dollars.", "Cheap!"]),
        ("J. R. Tolkien wrote it. Fine.", ["J. R. Tolkien wrote it.", "Fine."]),
        ("See https://example.com/a.b now. Done.", ["See https://example.com/a.b now.", "Done."]),
        ("Use fruits, e.g. apples. Then stop.", ["Use fruits, e.g. apples.", "Then stop."]),
        ("One.\n\nTwo without stop\n\nThree.", ["One.", "Two without stop", "Three."]),
        ("Really?! Yes.", ["Really?!", "Yes."]),
    ],
)
def test_sentence_splitter(text: str, expected: list[str]) -> None:
    assert [text[s:e] for s, e in sentence_spans(text)] == expected


# ---- F-CHK-05: paragraph ---------------------------------------------------------------------


def test_paragraphs_within_limit_are_packed() -> None:
    source = "Para one.\n\nPara two.\n\nPara three."
    chunks = chunk_text(source, cfg("paragraph", 100, 0))
    assert len(chunks) == 1
    assert chunks[0].text == source
    assert chunks[0].metadata["paragraphs"] == 3


def test_paragraphs_start_a_new_chunk_when_full() -> None:
    paras = ["a" * 40, "b" * 40, "c" * 40]
    source = "\n\n".join(paras)
    chunks = chunk_text(source, cfg("paragraph", 90, 0))
    assert [c.text for c in chunks] == [paras[0] + "\n\n" + paras[1], paras[2]]


def test_oversized_paragraph_is_split_not_emitted_whole() -> None:
    long_para = " ".join(f"w{i}" for i in range(200))
    source = "Short intro.\n\n" + long_para
    chunks = chunk_text(source, cfg("paragraph", 100, 0))
    assert chunks[0].text == "Short intro."
    assert len(chunks) > 3
    assert all(len(c.text) <= 100 for c in chunks)


# ---- F-CHK-06: recursive ---------------------------------------------------------------------


def test_recursive_prefers_blank_lines_then_newlines_then_spaces() -> None:
    a = "alpha " * 6  # 35 chars once stripped
    b = "line one\nline two\nline three"
    source = a.strip() + "\n\n" + b
    chunks = chunk_text(source, cfg("recursive", 40, 0))
    assert chunks[0].text == a.strip()
    assert chunks[1].text.startswith("line one")
    # the blank line is the first split point, never the middle of a word
    assert all(not c.text.startswith("ine") for c in chunks)
    assert "\n\n" not in "".join(c.text for c in chunks)


def test_recursive_no_separators_hard_windows() -> None:
    chunks = chunk_text("x" * 100, cfg("recursive", 32, 0))
    assert [len(c.text) for c in chunks] == [32, 32, 32, 4]
    assert [c.start_char for c in chunks] == [0, 32, 64, 96]


def test_recursive_offsets_are_exact_even_with_repeated_text() -> None:
    source = ("repeat me. " * 30).strip()
    for c in chunk_text(source, cfg("recursive", 64, 12)):
        assert source[c.start_char : c.end_char] == c.text


def test_recursive_overlap_applies_at_every_join() -> None:
    source = " ".join(f"word{i:03d}" for i in range(200))
    chunks = chunk_text(source, cfg("recursive", 80, 25))
    assert len(chunks) > 3
    for prev, nxt in itertools.pairwise(chunks):
        assert nxt.start_char < prev.end_char
        assert prev.end_char - nxt.start_char <= 25
