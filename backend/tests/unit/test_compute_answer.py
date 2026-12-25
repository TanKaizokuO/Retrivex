"""What the chunking child sends back: repeated metadata once, under a limit of its own, and the
same chunks as before (review B4, finding 8).

covers: F-CHK-01, F-CHK-03, X-BEN-01
"""

from typing import Any

import pytest

from retrivex import compute, isolation
from retrivex.chunking.base import ChunkConfig, ChunkingContext
from retrivex.chunking.registry import chunk_text
from retrivex.config import Settings

SETTINGS = Settings(environment="test")
# One long heading over a long section: every part of it carries the title and the path.
HEADED = "# " + "h" * 1000 + "\n\n" + "word " * 80_000 + "\n\n## second\n\n" + "other " * 20_000
SENTENCES = "One two three. Four five six! Seven eight nine? " * 400
CASES: list[tuple[str, dict[str, Any], str]] = [
    ("heading_based", {"chunk_size": 100, "overlap": 10}, HEADED),
    ("heading_based", {"chunk_size": 8192}, "intro\n\n# a\n\n1\n\n## b\n\ntext\n"),
    ("sentence_window", {"chunk_size": 200}, SENTENCES),
    ("paragraph", {"chunk_size": 64, "overlap": 0}, "a b c.\n\n" * 300),
    (
        "code_aware",
        {"chunk_size": 64, "overlap": 0},
        "```py\ndef f():\n    return 1\n```\n\nProse. " * 100,
    ),
]


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Send everything to the child; the size of each answer."""
    sizes: list[int] = []
    run = isolation.run_child

    async def measured(*args: Any, **kwargs: Any) -> tuple[int, bytes]:
        status, output = await run(*args, **kwargs)
        sizes.append(len(output))
        return status, output

    monkeypatch.setattr(isolation, "run_child", measured)
    monkeypatch.setattr(compute, "INLINE_MAX_CHARS", 0)
    return sizes


async def in_child(method: str, options: dict[str, Any], text: str) -> Any:
    config = ChunkConfig(method=method, **options)
    return await compute.chunk_plain(
        SETTINGS, text, config, title="t", metadata={"file_type": "md"}
    )


@pytest.mark.parametrize(("method", "options", "text"), CASES)
async def test_the_chunks_are_those_of_the_process_itself(
    answers: list[int], method: str, options: dict[str, Any], text: str
) -> None:
    config = ChunkConfig(method=method, **options)
    context = ChunkingContext(title="t", metadata={"file_type": "md"})
    expected = chunk_text(text, config, context)
    assert len(expected) > 1
    got = await in_child(method, options, text)
    assert got == expected
    # The key order of the metadata too, and no chunk's mapping is another's.
    assert [list(c.metadata) for c in got] == [list(c.metadata) for c in expected]
    assert len({id(c.metadata) for c in got}) == len(got)


async def test_metadata_that_repeats_is_sent_once(answers: list[int]) -> None:
    chunks = await in_child("heading_based", {"chunk_size": 100}, HEADED)
    assert sum(len(str(c.metadata)) for c in chunks) > 8 * len(HEADED)  # what it used to send
    assert answers[0] < 200 * len(chunks)  # offsets and references, whatever the heading is


async def test_the_answer_has_its_own_limit(
    answers: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert SETTINGS.compute_max_memory_mb > compute.CHUNK_ANSWER_MAX_MB
    monkeypatch.setattr(compute, "CHUNK_ANSWER_MAX_MB", 0)
    with pytest.raises(compute.ChunkingLimitError):
        await in_child("heading_based", {"chunk_size": 100}, HEADED)
