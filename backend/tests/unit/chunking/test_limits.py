"""Bounds on what one request can cost: matching time, output size and chunk size (review A1).

covers: F-CHK-01, F-CHK-03, F-CHK-07, F-CHK-08, F-CHK-09
"""

import time
import uuid
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from retrivex.chunking import ChunkConfig, chunk_text
from retrivex.chunking.headings import find_fenced_blocks, find_headings
from retrivex.errors import AppError, ErrorCode
from retrivex.services import chunking_service

LONG = 100_000


@pytest.mark.parametrize(
    ("method", "text"),
    [
        ("heading_based", "# a" + " " * LONG + "b"),
        ("code_aware", "```x" + " " * LONG + "y"),
        ("heading_based", "# a" + " " * LONG + "#b"),
    ],
    ids=["atx-title", "fence-info", "atx-closing"],
)
def test_long_space_run_is_matched_in_linear_time(method: str, text: str) -> None:
    start = time.perf_counter()
    assert chunk_text(text, ChunkConfig(method=method))
    assert time.perf_counter() - start < 1.0


@pytest.mark.parametrize(
    ("line", "title"),
    [
        ("# Title", "Title"),
        ("## Title ##  ", "Title"),
        ("# Title \t#\r", "Title"),
        ("# Title##", "Title##"),
        ("# a # b", "a # b"),
        ("# ##", "##"),
        ("#   ", ""),
    ],
)
def test_atx_titles(line: str, title: str) -> None:
    assert [h.title for h in find_headings(line)] == [title]


@pytest.mark.parametrize(
    ("line", "language"),
    [("```python", "python"), ("~~~  py  title  ", "py"), ("```  ", None)],
)
def test_fence_language(line: str, language: str | None) -> None:
    assert [b.language for b in find_fenced_blocks(line)] == [language]


@pytest.mark.parametrize(("size", "overlap"), [(512, 511), (512, 257), (8192, 8191), (33, 17)])
def test_overlap_above_half_the_size_is_refused(size: int, overlap: int) -> None:
    with pytest.raises(ValidationError, match=f"at most half of chunk_size.*{size // 2} or less"):
        ChunkConfig(method="fixed", chunk_size=size, overlap=overlap)


@pytest.mark.parametrize(("size", "overlap"), [(512, 256), (33, 16), (32, 16)])
def test_overlap_of_half_the_size_is_allowed(size: int, overlap: int) -> None:
    chunks = chunk_text(
        "word " * 2000, ChunkConfig(method="fixed", chunk_size=size, overlap=overlap)
    )
    assert sum(len(c.text) for c in chunks) <= 2 * len("word " * 2000)


@pytest.mark.parametrize(("window", "overlap"), [(1000, 999), (3, 2), (0, 2), (2, 2), (1, 1)])
def test_window_overlap_above_half_the_window_is_refused(window: int, overlap: int) -> None:
    for extra in (
        {"method": "sentence_window"},
        {"method": "contextual", "base_method": "sentence_window"},
    ):
        with pytest.raises(ValidationError, match=r"window_overlap.*at most half"):
            ChunkConfig(window_size=window, window_overlap=overlap, **extra)


@pytest.mark.parametrize(("window", "overlap"), [(0, 0), (0, 1), (3, 1), (4, 2), (1000, 500)])
def test_window_overlap_of_half_the_window_is_allowed(window: int, overlap: int) -> None:
    ChunkConfig(method="sentence_window", window_size=window, window_overlap=overlap)


def test_window_overlap_is_ignored_by_other_methods() -> None:
    ChunkConfig(method="recursive", window_overlap=5)


def _project(stored: object) -> SimpleNamespace:
    return SimpleNamespace(id=uuid.uuid4(), corpus_config={"chunking": stored})


@pytest.mark.parametrize(
    ("stored", "reason"),
    [
        ({"method": "fixed", "chunk_size": 512, "overlap": 511}, "at most half of chunk_size"),
        ({"method": "sentence_window", "window_overlap": 2}, "window_overlap"),
        ({"chunk_size": 5}, "chunk_size"),
    ],
)
def test_stored_config_that_breaks_a_rule_is_a_validation_error(
    stored: dict[str, object], reason: str
) -> None:
    with pytest.raises(AppError) as caught:
        chunking_service.resolve_config(_project(stored), None)  # type: ignore[arg-type]
    assert caught.value.code is ErrorCode.VALIDATION_ERROR
    assert caught.value.status_code == 422
    assert reason in caught.value.message and "stored chunking settings" in caught.value.message


@pytest.mark.parametrize(
    "text",
    [
        "".join(f"2026-01-01 INFO request {i} served\n" for i in range(3000)),
        "all lower case words without any stop " * 2600,
        "这是一个没有标点的句子" * 9000,
    ],
    ids=["log-lines", "lowercase-prose", "chinese"],
)
def test_sentence_window_splits_sentences_longer_than_the_size(text: str) -> None:
    assert len(text) > 90_000
    chunks = chunk_text(text, ChunkConfig(method="sentence_window", chunk_size=512))
    assert all(len(c.text) <= 3 * 512 + 2 for c in chunks)
    covered = sum(len("".join(c.text.split())) for c in chunks)
    assert covered == len("".join(text.split()))
    assert all(text[c.start_char : c.end_char] == c.text for c in chunks)


@pytest.mark.parametrize(
    "line",
    ["class a" + " " * LONG + "x", "function" + " " * LONG + "x", "class " + "a" * 2 * LONG],
    ids=["python-class", "js-function", "js-class"],
)
def test_long_definition_like_line_is_matched_in_linear_time(line: str) -> None:
    start = time.perf_counter()
    assert chunk_text(line, ChunkConfig(method="code_aware"))
    assert time.perf_counter() - start < 1.0
