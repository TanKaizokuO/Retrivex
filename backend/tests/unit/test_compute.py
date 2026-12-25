"""Analysis and chunking of large texts in a capped, killable child process. covers: F-ANL-05"""

import asyncio
import json
import os
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from retrivex import compute, compute_child, isolation
from retrivex.analysis import report
from retrivex.analysis.profile import profile_text
from retrivex.chunking import ChunkConfig, ChunkingContext, ChunkingError, chunk_text
from retrivex.chunking.registry import list_specs
from retrivex.compute import ChunkingLimitError, ComputeLimitError
from retrivex.config import Settings
from retrivex.recommend import vocabulary

SOURCE = Path(__file__).resolve().parents[2] / "src" / "retrivex"
DOCS = Path(__file__).resolve().parents[1] / "fixtures" / "docs"
PLAIN = [s.name for s in list_specs() if not (s.needs_embedder or s.needs_llm)]
# Values that differ from the defaults, so that a child that used its own settings would differ.
SETTINGS = Settings(
    _env_file=None,
    default_embedding_model="retrivex-hash-768",
    llm_model="gpt-4o",
    contextual_max_doc_chars=1234,
)


def corpus_text() -> str:
    """Prose, headings, a table, code and lists, plus characters that JSON escapes."""
    parts = [(DOCS / name).read_text(encoding="utf-8") for name in ("faq.txt", "code.py")]
    parts.append(
        "\n# Guide\n\n## Setup\n\n1. Install it.\n2. Run it.\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n"
        "```python\ndef f(x):\n    return x\n```\n\n"
        'Quotes " and \\ back\\slashes, tabs\there, é, 中文, \u2028 and \x00 too.\n\n'
    )
    return "".join(parts) * 3


@pytest.fixture
def in_child(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[bytes]]:
    """Every input goes to the child; yields the requests sent."""
    sent: list[bytes] = []
    real = isolation.run_child

    async def recording(module: str, request: bytes, **kwargs: Any) -> tuple[int, bytes]:
        sent.append(request)
        return await real(module, request, **kwargs)

    monkeypatch.setattr(compute, "INLINE_MAX_CHARS", 0)
    monkeypatch.setattr(isolation, "run_child", recording)
    yield sent


def children() -> list[int]:
    """Compute processes started by this one and still present (Linux)."""
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            parent = int((entry / "stat").read_text().rsplit(")", 1)[1].split()[1])
            command = (entry / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if parent == os.getpid() and compute.CHILD_MODULE.encode() in command:
            found.append(int(entry.name))
    return found


def same(result: dict[str, Any]) -> str:
    """The JSON of a result without the time it was made."""
    return json.dumps({k: v for k, v in result.items() if k != "analyzed_at"})


async def test_a_corpus_analysed_in_the_child_equals_the_one_in_process(
    in_child: list[bytes],
) -> None:
    sources = [
        report.Source("a.md", text=corpus_text()),
        report.Source("b.txt", text="Short prose. " * 40),
        report.Source("c.txt", error="Invalid file"),
        report.Source("d.txt", text="   "),
    ]
    here = report.analyze_corpus(
        sources,
        vocabulary=vocabulary.build(SETTINGS),
        file_count=60,
        priority="cost",
        budget="free",
    )
    there = await compute.analyze_corpus(
        SETTINGS, sources, file_count=60, priority="cost", budget="free"
    )
    assert same(there) == same(here)
    assert (
        there["recommended_config"]["embedding_model"]
        == here["recommended_config"]["embedding_model"]
    )
    assert len(in_child) == 1


async def test_a_text_analysed_in_the_child_equals_the_one_in_process(
    in_child: list[bytes],
) -> None:
    text = corpus_text()
    here = report.analyze_text(
        "a.md", text, vocabulary=vocabulary.build(SETTINGS), priority="speed", budget="low"
    )
    there = await compute.analyze_text(SETTINGS, "a.md", text, priority="speed", budget="low")
    assert json.dumps(there) == json.dumps(here)
    assert len(in_child) == 1


@pytest.mark.parametrize("doc_type", [None, "legal"])
async def test_a_profile_from_the_child_equals_the_one_in_process(
    in_child: list[bytes], doc_type: str | None
) -> None:
    text = corpus_text() + "\ud800 a lone surrogate, as a JSON body may hold."
    there = await compute.profile_of(SETTINGS, text, doc_type)
    assert json.dumps(there) == json.dumps(profile_text(text, doc_type))
    assert len(in_child) == 1


@pytest.mark.parametrize("method", PLAIN)
async def test_chunks_from_the_child_equal_those_in_process(
    in_child: list[bytes], method: str
) -> None:
    text = corpus_text()
    config = ChunkConfig(method=method, chunk_size=300, overlap=40)
    metadata = {"file_type": "md", "headings": [{"level": 1, "title": "Guide", "start": 0}]}
    here = chunk_text(text, config, ChunkingContext(title="T", metadata=metadata))
    there = await compute.chunk_plain(SETTINGS, text, config, title="T", metadata=metadata)
    assert there == here
    assert here and len(in_child) == 1


def test_every_strategy_is_either_plain_or_calls_a_model() -> None:
    assert {"semantic", "contextual"} == {s.name for s in list_specs()} - set(PLAIN)


def test_the_child_is_sent_every_setting_the_engine_reads() -> None:
    read = {
        name
        for folder in ("analysis", "recommend")
        for path in (SOURCE / folder).rglob("*.py")
        if path.name != "vocabulary.py"  # `build` reads more, and runs in the parent
        for name in re.findall(r"\b(?:vocab|vocabulary)\.settings\.(\w+)", path.read_text())
    }
    read |= set(
        re.findall(r"self\.settings\.(\w+)", (SOURCE / "recommend" / "vocabulary.py").read_text())
    )
    assert read == set(compute.ENGINE_SETTINGS)


async def test_no_secret_reaches_the_child(
    in_child: list[bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("OPENAI_API_KEY", "RETRIVEX_SECRET_KEY", "RETRIVEX_DATABASE_URL", "HF_TOKEN"):
        monkeypatch.setenv(name, "s3cret-from-env")
    environments: list[dict[str, str]] = []
    real = asyncio.create_subprocess_exec

    async def recording(*args: str, **kwargs: Any) -> Any:
        environments.append(kwargs["env"])
        return await real(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", recording)
    settings = Settings(
        _env_file=None,
        openai_api_key="s3cret-openai",
        llm_api_key="s3cret-llm",
        cohere_api_key="s3cret-cohere",
        secret_key="s3cret-" + "x" * 40,
        database_url="postgresql+asyncpg://u:s3cret-db@127.0.0.1:1/x",
    )
    await compute.analyze_text(settings, "a", corpus_text(), priority="cost", budget="free")
    await compute.chunk_plain(
        settings, corpus_text(), ChunkConfig(method="fixed"), title="T", metadata={}
    )
    assert len(in_child) == len(environments) == 2
    for sent in (*in_child, *(json.dumps(env).encode() for env in environments)):
        assert b"s3cret" not in sent


async def test_a_child_over_the_time_limit_is_killed(in_child: list[bytes]) -> None:
    settings = Settings(_env_file=None, analysis_timeout_seconds=0.2, chunking_timeout_seconds=0.2)
    text = "word and another. " * 400_000  # seconds of work
    started = time.monotonic()
    with pytest.raises(ComputeLimitError, match=r"longer than 0\.2 seconds"):
        await compute.analyze_text(settings, "a", text, priority="cost", budget="free")
    config = ChunkConfig(method="recursive", chunk_size=32, overlap=16)
    with pytest.raises(ChunkingLimitError, match=r"longer than 0\.2 seconds") as info:
        await compute.chunk_plain(settings, text, config, title=None, metadata={})
    assert isinstance(info.value, ChunkingError)  # reported on the file, like other chunking errors
    assert time.monotonic() - started < 10
    assert children() == []


async def test_a_child_over_the_memory_limit_is_stopped(in_child: list[bytes]) -> None:
    settings = Settings(_env_file=None, compute_max_memory_mb=8)
    text = "word and another. " * 200_000
    with pytest.raises(ComputeLimitError, match="8 MB memory limit"):
        await compute.analyze_text(settings, "a", text, priority="cost", budget="free")
    assert children() == []


async def test_cancelling_the_caller_kills_the_child(in_child: list[bytes]) -> None:
    text = "word and another. " * 400_000
    task = asyncio.create_task(
        compute.analyze_text(SETTINGS, "a", text, priority="cost", budget="free")
    )
    async with asyncio.timeout(20):
        while not children():  # noqa: ASYNC110 - another process, there is no event
            await asyncio.sleep(0.02)
    pids = children()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert children() == []
    for pid in pids:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


async def test_only_compute_concurrency_children_run_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    running = peak = 0

    async def fake(module: str, request: bytes, **kwargs: Any) -> tuple[int, bytes]:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.05)
        running -= 1
        return 0, b'{"ok": true, "result": {"strings": [], "spans": []}}'

    monkeypatch.setattr(compute, "INLINE_MAX_CHARS", 0)
    monkeypatch.setattr(isolation, "run_child", fake)
    await asyncio.gather(
        *(
            compute.chunk_plain(SETTINGS, "text", ChunkConfig(), title=None, metadata={})
            for _ in range(5)
        )
    )
    assert peak == SETTINGS.compute_max_concurrency == 2


async def test_a_small_text_stays_in_process(monkeypatch: pytest.MonkeyPatch) -> None:
    async def refuse(*args: Any, **kwargs: Any) -> tuple[int, bytes]:
        raise AssertionError("a child was started")

    monkeypatch.setattr(isolation, "run_child", refuse)
    text = "x. " * (compute.INLINE_MAX_CHARS // 3)
    assert len(text) <= compute.INLINE_MAX_CHARS
    await compute.profile_of(SETTINGS, text, None)


@pytest.mark.parametrize(
    ("request_extra", "kind"),
    [({"config": {"method": "nope"}}, "chunking"), ({"config": {}, "text": None}, "unexpected")],
)
def test_the_child_names_a_failure_without_quoting_the_text(
    request_extra: dict[str, Any], kind: str
) -> None:
    request = {
        "task": "chunk",
        "text": "the secret words",
        "title": None,
        "metadata": {},
        "max_memory_bytes": 0,
        **request_extra,
    }
    answer = json.loads(compute_child._answer(request))
    assert (answer["ok"], answer["kind"]) == (False, kind)
    assert "secret words" not in json.dumps(answer)
