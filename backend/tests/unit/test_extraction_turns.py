"""Whose turn it is to extract: one child per user, a bounded wait for a request, an unbounded
one for a job.

covers: F-DOC-08
"""

import asyncio
import contextvars
import uuid
from pathlib import Path
from typing import Any

import pytest

from retrivex import isolation
from retrivex.errors import AppError
from retrivex.ingest import isolated
from retrivex.ingest.extraction import Extraction
from retrivex.ingest.isolated import Limits, extract_isolated

LIMITS = Limits(timeout_seconds=20, max_memory_mb=512, max_output_mb=1, max_concurrency=2)
ALICE, BOB = uuid.uuid4(), uuid.uuid4()


class Children:
    """Stands in for the extraction child: each runs until the test releases it."""

    def __init__(self) -> None:
        self.running: list[str] = []
        self.release = asyncio.Event()

    async def run(self, request: bytes, *_: Any) -> tuple[int, bytes]:
        name = request.decode().split('"filename": "')[1].split('"')[0]
        self.running.append(name)
        try:
            await self.release.wait()
        finally:
            self.running.remove(name)
        return 0, b""


@pytest.fixture
def children(monkeypatch: pytest.MonkeyPatch) -> Children:
    stub = Children()
    monkeypatch.setattr(isolated, "_run", stub.run)
    monkeypatch.setattr(
        isolated, "_result", lambda *_: Extraction(text="x", page_count=None, metadata={})
    )
    return stub


def ask(name: str, user: uuid.UUID, *, wait: float | None) -> asyncio.Task[Any]:
    """An extraction asked for by `user`, in its own context as a request or a job has."""

    async def work() -> Any:
        isolation.set_caller(user, wait_seconds=wait)
        return await extract_isolated(Path(name), "txt", name, LIMITS)

    return asyncio.create_task(work(), context=contextvars.copy_context())


async def settle() -> None:
    await asyncio.sleep(0.1)


async def test_one_user_extracts_one_file_at_a_time(children: Children) -> None:
    mine = [ask(f"alice-{i}", ALICE, wait=None) for i in range(3)]
    await settle()
    theirs = ask("bob", BOB, wait=5)
    await settle()
    assert children.running == ["alice-0", "bob"]  # a slot was left for someone else
    children.release.set()
    await asyncio.gather(*mine, theirs)


async def test_a_request_waits_only_so_long_for_its_turn(children: Children) -> None:
    first = ask("first", ALICE, wait=None)
    await settle()
    with pytest.raises(AppError) as refused:
        await asyncio.wait_for(ask("second", ALICE, wait=0.2), 5)
    assert refused.value.status_code == 429
    assert refused.value.details == {"reason": "busy"}
    children.release.set()
    await first
