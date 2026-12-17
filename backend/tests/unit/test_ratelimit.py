"""Sliding-window limiter. covers: X-RL-01"""

import uuid

import pytest

from retrivex.ratelimit import SlidingWindowLimiter


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_allows_up_to_limit_then_blocks() -> None:
    clock = FakeClock()
    limiter = SlidingWindowLimiter(3, 60, clock)
    user = uuid.uuid4()
    assert [limiter.check(user) for _ in range(3)] == [None, None, None]
    retry = limiter.check(user)
    assert retry is not None and retry == pytest.approx(60.0)


def test_window_slides() -> None:
    clock = FakeClock()
    limiter = SlidingWindowLimiter(2, 60, clock)
    user = uuid.uuid4()
    assert limiter.check(user) is None
    clock.now += 30
    assert limiter.check(user) is None
    clock.now += 10  # first hit is 40s old: still blocked
    retry = limiter.check(user)
    assert retry == pytest.approx(20.0)
    clock.now += 21  # first hit is now 61s old
    assert limiter.check(user) is None


def test_users_are_independent() -> None:
    limiter = SlidingWindowLimiter(1, 60, FakeClock())
    a, b = uuid.uuid4(), uuid.uuid4()
    assert limiter.check(a) is None
    assert limiter.check(a) is not None
    assert limiter.check(b) is None


def test_blocked_calls_do_not_extend_the_window() -> None:
    clock = FakeClock()
    limiter = SlidingWindowLimiter(1, 60, clock)
    user = uuid.uuid4()
    assert limiter.check(user) is None
    clock.now += 59
    assert limiter.check(user) is not None
    clock.now += 2
    assert limiter.check(user) is None


def test_rejects_bad_configuration() -> None:
    with pytest.raises(ValueError):
        SlidingWindowLimiter(0)
