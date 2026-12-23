"""Where chunks and sections begin and end: line endings, headings and words (review A1).

covers: F-CHK-04, F-CHK-06, F-CHK-07, F-CHK-11
"""

import pytest

from retrivex.chunking import ChunkConfig, ChunkingContext, chunk_text
from retrivex.chunking.headings import find_headings


@pytest.mark.parametrize("method", ["recursive", "heading_based"])
def test_crlf_text_splits_at_paragraphs_like_lf_text(method: str) -> None:
    lf = "\n\n".join(
        "\n".join(f"Para {i} line {j} alpha beta gamma delta" for j in range(7)) for i in range(8)
    )
    crlf = lf.replace("\n", "\r\n")
    config = ChunkConfig(method=method, chunk_size=400, overlap=0)
    chunks = chunk_text(crlf, config)
    assert [c.text.replace("\r", "") for c in chunks] == [c.text for c in chunk_text(lf, config)]
    assert all(crlf[c.start_char : c.end_char] == c.text for c in chunks)


FRONT_MATTER = "---\ntitle: Guide\n# a comment\nauthor: a\n---\n\nbody\n"


@pytest.mark.parametrize("text", [FRONT_MATTER, FRONT_MATTER.replace("\n", "\r\n")])
def test_front_matter_is_not_a_heading(text: str) -> None:
    assert find_headings(text) == []


@pytest.mark.parametrize(
    ("text", "titles"),
    [
        ("---\n\n# Title\nNote: x\n---\n", ["Title", "Note: x"]),  # a rule, then a blank line
        ("---\n# Title\n\ntext\n---\n", ["Title", "text"]),  # no key: not front matter
        ("---\ntitle: a\n# Never closed\n", ["Never closed"]),
        ("intro\n\n---\nauthor: a\n---\n", ["author: a"]),  # not at the start of the document
        ("---\ntitle: a\n...\n# After\n", ["After"]),
    ],
)
def test_only_front_matter_at_the_start_is_skipped(text: str, titles: list[str]) -> None:
    assert [h.title for h in find_headings(text)] == titles


SOURCE = "import os\n\n# retry settings\nMAX = 3\n\n# ---------------\n# helpers\n"


def test_comments_in_code_files_are_not_headings() -> None:
    assert find_headings(SOURCE, file_type="code") == []
    assert [h.title for h in find_headings(SOURCE)] != []  # other types are still scanned


def test_the_file_name_line_of_a_code_file_stays_its_heading() -> None:
    text = f"# File: retry.py\n\n{SOURCE}"  # what extraction stores for a code file
    assert [(h.level, h.title) for h in find_headings(text, file_type="code")] == [
        (1, "File: retry.py")
    ]


@pytest.mark.parametrize("method", ["heading_based", "contextual"])
def test_chunkers_take_the_file_type_from_the_document_metadata(method: str) -> None:
    context = ChunkingContext(metadata={"file_type": "code"})
    chunks = chunk_text(SOURCE, ChunkConfig(method=method, chunk_size=40, overlap=0), context)
    assert all("retry settings" not in str(c.metadata) for c in chunks if method != "contextual")
    assert all("Section:" not in c.metadata.get("context", "") for c in chunks)


def test_sentence_chunker_uses_line_ends_before_cutting_inside_a_token() -> None:
    text = "\n".join(f"identifier_{i:04d}" for i in range(100))
    chunks = chunk_text(text, ChunkConfig(method="sentence", chunk_size=130, overlap=0))
    assert all(c.end_char == len(text) or text[c.end_char] == "\n" for c in chunks)


def test_overlap_starts_at_the_base_when_the_only_blank_is_just_before_it() -> None:
    text = "x" * 60 + " " + "y" * 20
    chunks = chunk_text(text, ChunkConfig(method="sentence", chunk_size=64, overlap=20))
    assert chunks[-1].text == "y" * 20


def test_overlap_still_cuts_unbroken_text() -> None:
    chunks = chunk_text("x" * 200, ChunkConfig(method="sentence", chunk_size=64, overlap=20))
    assert chunks[1].start_char == chunks[0].end_char - 20
