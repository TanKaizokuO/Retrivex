"""Regression tests for review A2 (chunking with models): the pure strategies."""

from collections.abc import Sequence

import pytest

from retrivex.chunking import Chunk, ChunkConfig, ChunkingContext, chunk_text
from retrivex.chunking.base import ContextOutcome, ContextRequest

# -- A2-1: the label of a chunk whose overlap starts in the previous section ---------------------

SECTIONS = (
    "# Alpha\n\n"
    "Alpha keeps the first records. It lists every alpha item in order.\n\n"
    "# Beta\n\n"
    "Beta keeps the other records. It lists every beta item in order.\n"
)


@pytest.mark.parametrize("base", ["recursive", "sentence", "paragraph", "heading_based"])
def test_a_contextual_chunk_is_labelled_from_where_it_starts_without_overlap(base: str) -> None:
    config = ChunkConfig(
        method="contextual", base_method=base, chunk_size=128, overlap=50, min_chunk_size=10
    )
    chunks = chunk_text(SECTIONS, config, ChunkingContext(title="doc"))
    beta = SECTIONS.index("# Beta")
    body = SECTIONS.index("Beta keeps")
    (chunk,) = [c for c in chunks if c.start_char <= body < c.end_char]
    assert chunk.metadata["context"].startswith("Document: doc. Section: Beta. Beta keeps")
    for c in chunks:
        if c.end_char <= beta:
            assert "Section: Alpha." in c.metadata["context"]


def test_the_overlap_case_of_a2_1_really_starts_in_the_previous_section() -> None:
    """The precondition of the test above: without it the label could not be wrong."""
    config = ChunkConfig(method="recursive", chunk_size=128, overlap=50)
    body = SECTIONS.index("Beta keeps")
    (chunk,) = [c for c in chunk_text(SECTIONS, config) if c.start_char <= body < c.end_char]
    assert chunk.start_char < SECTIONS.index("# Beta")


# -- A2-5: documented, not changed ----------------------------------------------------------------


def _by_first_word(texts: Sequence[str]) -> list[list[float]]:
    """One axis per first word: sentences with the same first word are identical, others not."""
    axes = ["Apple", "Bear", "Cloud", "Door"]
    return [[1.0 if t.startswith(a) else 0.0 for a in axes] for t in texts]


def test_semantic_makes_no_split_when_the_largest_distance_is_tied() -> None:
    """Review A2-5, kept on purpose (see the module docstring): the rule is strictly "above the
    percentile", so when the cutoff equals the largest distance nothing is above it."""
    text = "Apple one. Apple two. Bear three. Cloud four. Door five."
    config = ChunkConfig(method="semantic", chunk_size=512, min_chunk_size=10)
    chunks = chunk_text(text, config, ChunkingContext(embedder=_by_first_word))
    assert [c.text for c in chunks] == [text]  # distances 0, 1, 1, 1; cutoff 1; none above


# -- A2-7: a source file is told apart by its type ------------------------------------------------

SOURCE = (
    "def first():\n"
    '    """Use it like this:\n\n'
    "```python\n"
    "first()\n"
    "```\n"
    '    """\n'
    "    return 1\n\n\n"
    "def second():\n"
    "    return 2\n"
)


def _code_aware(text: str, file_type: str | None, size: int = 80) -> list[Chunk]:
    metadata = {} if file_type is None else {"file_type": file_type}
    config = ChunkConfig(method="code_aware", chunk_size=size, overlap=0)
    return chunk_text(text, config, ChunkingContext(metadata=metadata))


def test_a_code_file_with_a_fence_in_a_docstring_is_still_one_code_region() -> None:
    chunks = _code_aware(SOURCE, "code")
    assert {c.metadata["type"] for c in chunks} == {"code"}
    assert {c.metadata["language"] for c in chunks} == {"python"}
    assert any(c.text.startswith("def second") for c in chunks)


@pytest.mark.parametrize("file_type", ["md", "txt", "pdf", "docx", "html"])
def test_a_line_that_looks_like_a_definition_does_not_make_a_document_code(
    file_type: str,
) -> None:
    text = "class schedule:\n\nLessons start at nine.\n\nThey end at noon."
    chunks = _code_aware(text, file_type, size=40)
    assert {c.metadata["type"] for c in chunks} == {"prose"}


@pytest.mark.parametrize("file_type", [None, "unknown"])
def test_without_a_known_type_definitions_still_mark_a_source_file(file_type: str | None) -> None:
    chunks = _code_aware("def f():\n    return 1\n", file_type)
    assert [c.metadata["type"] for c in chunks] == ["code"]


# -- A2-8: a decorator over several lines stays with its definition --------------------------------

FILLER = "def before():\n    return 'xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx'\n\n\n"


@pytest.mark.parametrize(
    "decorated",
    [
        '@route(\n    "/a)",\n    methods=["GET"],  # one :)\n)\ndef handler():\n    return 1\n',
        "@first\n@second(\n    1,\n)\n@third\nasync def handler():\n    return 1\n",
        '@note("""\n) not the end\n""")\ndef handler():\n    return 1\n',
        "@Component({\n  selector: 'a}',\n})\nexport class Widget {\n}\n",
    ],
)
def test_a_multi_line_decorator_stays_with_its_definition(decorated: str) -> None:
    chunks = _code_aware(FILLER + decorated, "code", size=len(decorated) + 10)
    assert chunks[-1].text == decorated.rstrip("\n")


def test_an_unclosed_decorator_does_not_hide_the_next_definition() -> None:
    text = FILLER + "@broken(\n\n" + "def after():\n    return 'yyyyyyyyyyyyyyyyyyyyyyyy'\n"
    chunks = _code_aware(text, "code", size=80)
    assert any(c.text.startswith("def after") for c in chunks)


def test_long_decorator_lines_are_scanned_in_linear_time() -> None:
    text = "@d(" + '\\"' * 100_000 + "\n" + "def f():\n    pass\n"
    assert _code_aware(text, "code", size=8192)


# -- A2-10: semantic never cuts a token when a line break is available ----------------------------


def test_semantic_splits_a_space_free_column_between_lines() -> None:
    lines = [f"identifier_number_{i:04d}" for i in range(40)]
    text = "\n".join(lines)
    config = ChunkConfig(method="semantic", chunk_size=100, min_chunk_size=10)
    chunks = chunk_text(text, config)
    assert [line for c in chunks for line in c.text.split("\n")] == lines
    assert max(len(c.text) for c in chunks) <= 100


# -- A2-12: the context cache does not mix identical files with different names --------------------


def test_the_context_cache_is_keyed_by_title_as_well() -> None:
    calls: list[str] = []

    def write(request: ContextRequest) -> ContextOutcome:
        calls.append(request.title)
        return ContextOutcome(text=f"From {request.title}.", provider="test", model="m")

    cache: dict = {}  # type: ignore[type-arg]
    config = ChunkConfig(method="contextual")
    contexts = []
    for title in ("a.txt", "b.txt", "a.txt"):
        context = ChunkingContext(llm=write, title=title, doc_sha="same", cache=cache)
        contexts.append(chunk_text("One sentence.", config, context)[0].metadata["context"])
    assert contexts == ["From a.txt.", "From b.txt.", "From a.txt."]
    assert calls == ["a.txt", "b.txt"]
    assert len(cache) == 2
