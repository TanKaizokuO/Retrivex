"""Job handler registry and backoff (pure parts). covers: X-JOB-01"""

import pytest

from retrivex.jobs.queue import backoff_seconds
from retrivex.jobs.worker import HANDLERS, JobContext, register


def test_backoff_is_exponential() -> None:
    assert [backoff_seconds(n, 2.0) for n in (1, 2, 3, 4)] == [2.0, 4.0, 8.0, 16.0]
    assert backoff_seconds(3, 0) == 0


def test_register_rejects_duplicate_kind() -> None:
    async def first(ctx: JobContext) -> None:
        return None

    async def second(ctx: JobContext) -> None:
        return None

    register("unit-test-kind")(first)
    try:
        register("unit-test-kind")(first)  # re-registering the same function is fine
        with pytest.raises(ValueError, match="already registered"):
            register("unit-test-kind")(second)
    finally:
        HANDLERS.pop("unit-test-kind", None)


def test_builtin_noop_is_registered() -> None:
    assert "noop" in HANDLERS
