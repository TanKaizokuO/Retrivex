"""Invariant suite run over every implemented strategy (later phases join automatically).

covers: F-CHK-01, F-CHK-03, F-CHK-04, F-CHK-05, F-CHK-06
"""

import time

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from retrivex.chunking import (
    Chunk,
    ChunkConfig,
    chunk_text,
    get_spec,
    implemented_methods,
)

METHODS = implemented_methods()

FIXTURE_TEXTS: dict[str, str] = {
    "prose": (
        "Dr. Smith measured 3.14 units on Jan. 5. The result, e.g. a ratio of 2.5, was odd! "
        "Was it right? See https://example.com/a.b for details. J. R. Tolkien wrote it.\n\n"
        "A second paragraph follows here. It has several sentences. Each one is short.\n\n"
        "A third, much longer paragraph " + "keeps going with many words and no stop " * 40 + ".\n"
    ),
    "markdown": (
        "# Title\n\nIntro paragraph.\n\n## Section A\n\nText of A. More text.\n\n"
        "### Sub\n\n- item one\n- item two\n\nSetext Heading\n===============\n\nBody.\n"
    ),
    "code": (
        "def alpha(x):\n    return x + 1\n\n\nclass Beta:\n    def run(self):\n        pass\n\n"
        "function gamma() {\n  return 1;\n}\n"
    ),
    "no_separators": "x" * 3000,
    "long_words": "supercalifragilistic" * 100 + " tail",
    "unicode": "Café naïve — 日本語のテキスト。これは文です。 Ünïcödé text. Emoji 😀 here. " * 30,
    "whitespace_runs": "a   b\t\tc\n\n\n\nd     e\r\nf " * 50,
    "single_char": "a",
    "leading_trailing_ws": "   \n\n  hello world. Goodbye.  \n\n  ",
}

CONFIGS: list[tuple[int, int]] = [(32, 0), (32, 31), (64, 10), (100, 20), (512, 50), (8192, 0)]


def _config(method: str, size: int, overlap: int) -> ChunkConfig:
    return ChunkConfig(method=method, chunk_size=size, overlap=overlap)


def check_invariants(source: str, chunks: list[Chunk], config: ChunkConfig) -> None:
    spec = get_spec(config.method)
    covered = [False] * len(source)
    prev_start = -1
    for i, ch in enumerate(chunks):
        assert ch.index == i
        assert 0 <= ch.start_char < ch.end_char <= len(source)
        assert ch.text == source[ch.start_char : ch.end_char]
        assert ch.text.strip(), "whitespace-only chunk"
        assert ch.start_char > prev_start, "starts must strictly increase"
        prev_start = ch.start_char
        if spec.size_controlled:
            assert len(ch.text) <= config.chunk_size
        for p in range(ch.start_char, ch.end_char):
            covered[p] = True
    for pos, ch_ in enumerate(source):
        if not ch_.isspace():
            assert covered[pos], f"uncovered non-whitespace char at {pos}"


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("name", sorted(FIXTURE_TEXTS))
@pytest.mark.parametrize(("size", "overlap"), CONFIGS)
def test_fixture_texts(method: str, name: str, size: int, overlap: int) -> None:
    source = FIXTURE_TEXTS[name]
    config = _config(method, size, overlap)
    chunks = chunk_text(source, config)
    check_invariants(source, chunks, config)
    assert chunks == chunk_text(source, config), "output must be deterministic"


@pytest.mark.parametrize("method", METHODS)
def test_empty_and_whitespace_input_yield_no_chunks(method: str) -> None:
    config = _config(method, 64, 8)
    assert chunk_text("", config) == []
    assert chunk_text("  \n\t \n\n ", config) == []


_alphabet = st.sampled_from(list("abcXYZ019 \n\t.!?,;:-()'\"é日😀")) | st.sampled_from(
    ["\n\n", ". ", "Dr. ", "e.g. ", "3.14", "# H\n", "\n\n\n", "word ", "J. "]
)


@pytest.mark.parametrize("method", METHODS)
@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    parts=st.lists(_alphabet, max_size=400),
    size=st.integers(min_value=32, max_value=300),
    overlap_frac=st.floats(min_value=0.0, max_value=1.0),
)
def test_property_invariants(method: str, parts: list[str], size: int, overlap_frac: float) -> None:
    source = "".join(parts)
    overlap = min(size - 1, int(size * overlap_frac))
    config = _config(method, size, overlap)
    chunks = chunk_text(source, config)
    check_invariants(source, chunks, config)
    assert chunks == chunk_text(source, config)


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("separators", [True, False])
def test_large_input_is_fast(method: str, separators: bool) -> None:
    unit = (
        "Lorem ipsum dolor sit amet. Consectetur adipiscing elit.\n\n" if separators else "x" * 97
    )
    source = (unit * (200_000 // len(unit) + 1))[:200_000]
    config = _config(method, 512, 50)
    t0 = time.perf_counter()
    chunks = chunk_text(source, config)
    elapsed = time.perf_counter() - t0
    assert elapsed < 2.0, f"{method} took {elapsed:.2f}s"
    check_invariants(source, chunks, config)
