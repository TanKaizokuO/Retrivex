"""One failed poll of the job's state does not end long work; losing the lease does (review B4,
finding 7).

covers: X-JOB-01
"""

import asyncio
import uuid

import pytest
from sqlalchemy.exc import OperationalError

from retrivex.config import Settings
from retrivex.jobs.worker import JobCancelledError, JobContext


class Polled(JobContext):
    """A job whose state is read from a list of answers, then stays held."""

    answers: list[object]

    async def is_cancelled(self) -> bool:
        answer = self.answers.pop(0) if self.answers else False
        if isinstance(answer, BaseException):
            raise answer
        return bool(answer)


def job(*answers: object) -> Polled:
    ctx = Polled(
        job_id=uuid.uuid4(),
        owner_id=uuid.uuid4(),
        kind="test",
        payload={},
        attempt=1,
        lease="lease",
        sessionmaker=None,  # type: ignore[arg-type]
        settings=Settings(environment="test", job_poll_interval_seconds=0.01),
    )
    ctx.answers = list(answers)
    return ctx


FAILURES = [OperationalError("select 1", {}, Exception("gone")), ConnectionRefusedError()]


@pytest.mark.parametrize("failure", FAILURES, ids=["database", "network"])
async def test_a_failed_poll_does_not_end_the_work(failure: Exception) -> None:
    ctx = job(failure, failure)

    async def work() -> str:
        await asyncio.sleep(0.1)
        return "done"

    assert await ctx.abort_on_cancel(work()) == "done"
    assert ctx.answers == []


async def test_losing_the_lease_still_ends_the_work() -> None:
    ctx = job(FAILURES[1], True)
    stopped = asyncio.Event()

    async def work() -> None:
        try:
            await asyncio.sleep(30)
        finally:
            stopped.set()

    with pytest.raises(JobCancelledError):
        await asyncio.wait_for(ctx.abort_on_cancel(work()), 5)
    assert stopped.is_set()
