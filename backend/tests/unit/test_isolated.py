"""Extraction in a capped, killable child process. covers: F-DOC-06, F-DOC-07, F-DOC-08"""

import asyncio
import os
import signal
import time
from dataclasses import replace
from pathlib import Path

import pytest

from hostile import (
    damaged_docx,
    deep_json,
    indented_json,
    inflating_docx,
    slow_pdf,
    wide_docx,
)
from retrivex.ingest import isolated
from retrivex.ingest.extraction import ExtractionError, extract_file
from retrivex.ingest.isolated import (
    CHILD_MODULE,
    ExtractionCrashedError,
    ExtractionLimitError,
    Limits,
    TimeBudget,
    extract_isolated,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "docs"
LIMITS = Limits(timeout_seconds=20, max_memory_mb=512, max_output_mb=1, max_concurrency=4)


def write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def children() -> list[int]:
    """Extraction processes started by this one and still present (Linux)."""
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            parent = int((entry / "stat").read_text().rsplit(")", 1)[1].split()[1])
            command = (entry / "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if parent == os.getpid() and CHILD_MODULE.encode() in command:
            found.append(int(entry.name))
    return found


@pytest.mark.parametrize(
    ("name", "file_type"),
    [("report.pdf", "pdf"), ("guide.docx", "docx"), ("faq.txt", "txt"), ("code.py", "code")],
)
async def test_the_child_returns_what_in_process_extraction_returns(
    name: str, file_type: str
) -> None:
    here = extract_file(FIXTURES / name, file_type, name)
    there = await extract_isolated(FIXTURES / name, file_type, name, LIMITS)
    assert (there.text, there.page_count) == (here.text, here.page_count)
    assert there.metadata.keys() == here.metadata.keys()


async def test_a_bad_file_keeps_its_message(tmp_path: Path) -> None:
    path = write(tmp_path, "x.json", b"{nope")
    with pytest.raises(ExtractionError, match="Invalid JSON at line 1") as info:
        await extract_isolated(path, "json", "x.json", LIMITS)
    assert not isinstance(info.value, ExtractionLimitError)


@pytest.mark.parametrize(
    ("name", "file_type", "data"),
    [("grid.pdf", "pdf", slow_pdf()), ("wide.docx", "docx", wide_docx())],
    ids=["pdf-grid", "docx-gridspan"],
)
async def test_a_slow_file_is_stopped_at_the_timeout(
    tmp_path: Path, name: str, file_type: str, data: bytes
) -> None:
    assert len(data) < 64 * 1024
    path = write(tmp_path, name, data)
    started = time.monotonic()
    with pytest.raises(ExtractionLimitError, match="longer than 2 seconds"):
        await extract_isolated(path, file_type, name, replace(LIMITS, timeout_seconds=2))
    assert time.monotonic() - started < 8
    assert children() == []


async def test_a_file_over_the_memory_cap_is_stopped(tmp_path: Path) -> None:
    data = inflating_docx()
    assert len(data) < 200 * 1024
    path = write(tmp_path, "big.docx", data)
    with pytest.raises(ExtractionLimitError, match="64 MB memory limit"):
        await extract_isolated(path, "docx", "big.docx", replace(LIMITS, max_memory_mb=64))


async def test_text_over_the_output_cap_is_stopped(tmp_path: Path) -> None:
    data = indented_json()
    assert len(data) < 16 * 1024
    path = write(tmp_path, "wide.json", data)
    with pytest.raises(ExtractionLimitError, match="more than 1 MB of text"):
        await extract_isolated(path, "json", "wide.json", LIMITS)


async def test_deeply_nested_json_is_an_extraction_error(tmp_path: Path) -> None:
    for depth in (1200, 100_000):  # past the encoder's recursion limit, then the parser's
        path = write(tmp_path, "deep.json", deep_json(depth))
        with pytest.raises(ExtractionError, match="nesting is too deep"):
            await extract_isolated(path, "json", "deep.json", LIMITS)


async def test_a_lone_surrogate_becomes_a_replacement_character(tmp_path: Path) -> None:
    path = write(tmp_path, "s.json", b'{"a": "\\ud800"}')
    text = (await extract_isolated(path, "json", "s.json", LIMITS)).text
    assert "\ufffd" in text
    text.encode()


async def test_cancelling_the_caller_kills_the_child(tmp_path: Path) -> None:
    path = write(tmp_path, "grid.pdf", slow_pdf())
    task = asyncio.create_task(extract_isolated(path, "pdf", "grid.pdf", LIMITS))
    async with asyncio.timeout(10):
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


async def test_a_spent_time_budget_refuses_further_files(tmp_path: Path) -> None:
    path = write(tmp_path, "grid.pdf", slow_pdf())
    budget = TimeBudget(1.0)
    for _ in range(2):
        with pytest.raises(ExtractionLimitError, match="this request's files"):
            await extract_isolated(path, "pdf", "grid.pdf", LIMITS, budget=budget)
    assert budget.seconds <= 0


@pytest.mark.parametrize("kind", ["xml", "deflate"])
async def test_a_damaged_docx_is_a_bad_file_not_a_crash(tmp_path: Path, kind: str) -> None:
    path = write(tmp_path, "x.docx", damaged_docx(kind))
    with pytest.raises(ExtractionError, match="not a valid DOCX"):
        await extract_isolated(path, "docx", "x.docx", LIMITS)


async def test_a_child_killed_from_outside_may_be_retried(tmp_path: Path) -> None:
    path = write(tmp_path, "grid.pdf", slow_pdf())
    task = asyncio.create_task(extract_isolated(path, "pdf", "grid.pdf", LIMITS))
    async with asyncio.timeout(10):
        while not children():  # noqa: ASYNC110 - another process, there is no event
            await asyncio.sleep(0.02)
    os.kill(children()[0], signal.SIGKILL)
    with pytest.raises(ExtractionCrashedError):
        await task


# Simulated: a parent running in the background ignores SIGINT, and its children inherit that.
@pytest.mark.parametrize("sent", [signal.SIGTERM, signal.SIGINT, signal.SIGKILL])
async def test_the_signals_of_a_stop_or_the_system_are_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: signal.Signals
) -> None:
    async def killed(*args: object) -> tuple[int, bytes]:
        return -sent, b""

    monkeypatch.setattr(isolated, "_run", killed)
    with pytest.raises(ExtractionCrashedError) as info:
        await extract_isolated(tmp_path / "a.txt", "txt", "a.txt", LIMITS)
    # True whether it was stopped from outside or by the system for using too much memory.
    assert "ended from outside" in str(info.value)
    assert "512 MB memory limit" in str(info.value)
