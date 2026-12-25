"""Whose turn it is in the compute pool: one child per user, a bounded wait for a request, an
unbounded one for a job (review B4, finding 3).

covers: F-ANL-01, X-BEN-01
"""

import asyncio
import contextvars
import json
import uuid
from typing import Any

import pytest

from retrivex import compute, isolation
from retrivex.config import Settings
from retrivex.errors import AppError

LARGE = "word " * (compute.INLINE_MAX_CHARS // 5 + 1)
ALICE, BOB, CAROL = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


class Children:
    """Stands in for `isolation.run_child`: each child runs until the test releases it."""

    def __init__(self) -> None:
        self.running: list[str] = []
        self.started = 0
        self.peak = 0
        self.release = asyncio.Event()

    async def run(self, module: str, payload: bytes, **_: Any) -> tuple[int, bytes]:
        owner = json.loads(payload)["doc_type"]  # the tests say who asked
        self.running.append(owner)
        self.started += 1
        self.peak = max(self.peak, len(self.running))
        try:
            await self.release.wait()
        finally:
            self.running.remove(owner)
        return 0, json.dumps({"ok": True, "result": {}}).encode()


@pytest.fixture
def children(monkeypatch: pytest.MonkeyPatch) -> Children:
    stub = Children()
    monkeypatch.setattr(isolation, "run_child", stub.run)
    return stub


def settings(**overrides: Any) -> Settings:
    return Settings(environment="test", compute_max_concurrency=2, **overrides)


def ask(
    name: str, user: uuid.UUID, *, wait: float | None = None, config: Settings | None = None
) -> asyncio.Task[Any]:
    """A profile asked for by `user`, in its own context as a request or a job has."""

    async def work() -> Any:
        isolation.set_caller(user, wait_seconds=wait)
        return await compute.profile_of(config or settings(), LARGE, name)

    return asyncio.create_task(work(), context=contextvars.copy_context())


async def settle() -> None:
    await asyncio.sleep(0.1)


async def test_one_user_has_one_child_at_a_time(children: Children) -> None:
    mine = [ask("alice", ALICE) for _ in range(5)]
    await settle()
    assert children.running == ["alice"]
    theirs = ask("bob", BOB)
    await settle()
    assert sorted(children.running) == ["alice", "bob"]  # a slot was left for someone else
    children.release.set()
    await asyncio.gather(*mine, theirs)
    assert children.started == 6


async def test_the_limit_for_the_whole_process_stays(children: Children) -> None:
    tasks = [ask(n, user) for n, user in (("alice", ALICE), ("bob", BOB), ("carol", CAROL))]
    await settle()
    assert len(children.running) == 2
    children.release.set()
    await asyncio.gather(*tasks)
    assert children.peak == 2


@pytest.mark.parametrize("who", ["own", "shared"])
async def test_a_request_that_waits_too_long_is_429(children: Children, who: str) -> None:
    holders = [ask("alice", ALICE)]
    if who == "shared":
        holders.append(ask("bob", BOB))
    await settle()
    late = ask("late", ALICE if who == "own" else CAROL, wait=0.2)
    with pytest.raises(AppError) as refused:
        await late
    assert refused.value.status_code == 429
    assert refused.value.details == {"reason": "busy"}
    assert refused.value.headers is not None and int(refused.value.headers["Retry-After"]) > 0
    assert children.started == len(holders)
    children.release.set()
    await asyncio.gather(*holders)
    await asyncio.wait_for(ask("alice", ALICE, wait=1), 5)  # nothing was left held


async def test_a_job_waits_as_long_as_it_must(children: Children) -> None:
    first = ask("alice", ALICE)
    job = ask("job", ALICE, wait=None, config=settings(compute_wait_seconds=0.05))
    await asyncio.sleep(0.3)
    assert not job.done()
    children.release.set()
    await asyncio.gather(first, job)
    assert children.started == 2


async def test_waiters_that_give_up_leave_nothing_behind(children: Children) -> None:
    first = ask("alice", ALICE)
    waiting = [ask("alice", ALICE) for _ in range(3)] + [ask("bob", BOB), ask("carol", CAROL)]
    await settle()
    for task in (first, *waiting):
        task.cancel()
    await asyncio.gather(first, *waiting, return_exceptions=True)
    again = [ask("alice", ALICE), ask("bob", BOB)]
    await settle()
    assert sorted(children.running) == ["alice", "bob"]
    children.release.set()
    await asyncio.gather(*again)


def test_the_setting_has_a_default() -> None:
    assert Settings(environment="test").compute_wait_seconds == 30
