"""Login and register throttling, and hashing off the event loop (review section C)."""

import threading

import pytest
from starlette.requests import Request

from retrivex.auth import security
from retrivex.auth.throttle import AuthThrottle, client_address
from retrivex.config import Settings
from retrivex.errors import AppError
from retrivex.ratelimit import SlidingWindowLimiter


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def request(host: str, forwarded: str | None = None) -> Request:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded else []
    return Request({"type": "http", "headers": headers, "client": (host, 1234)})


def test_forwarded_for_is_ignored_without_a_trusted_proxy() -> None:
    assert client_address(request("10.0.0.1", "1.2.3.4"), trusted_proxy=False) == "10.0.0.1"


def test_behind_a_proxy_the_last_forwarded_entry_is_used() -> None:
    spoofed = request("10.0.0.1", "9.9.9.9, 1.2.3.4")
    assert client_address(spoofed, trusted_proxy=True) == "1.2.3.4"
    assert client_address(request("10.0.0.1", "junk"), trusted_proxy=True) == "10.0.0.1"


def test_ipv6_is_grouped_by_64() -> None:
    one = client_address(request("2001:db8::1"), trusted_proxy=False)
    two = client_address(request("2001:db8::ffff"), trusted_proxy=False)
    assert one == two == "2001:db8::/64"


def test_email_limit_holds_across_addresses_and_clears_within_a_minute() -> None:
    clock = Clock()
    throttle = AuthThrottle(Settings(login_rate_limit_per_email=2), clock=clock)
    throttle.check_login(request("10.0.0.1"), "a@example.com")
    throttle.check_login(request("10.0.0.2"), "a@example.com")
    with pytest.raises(AppError) as caught:
        throttle.check_login(request("10.0.0.3"), "a@example.com")
    assert caught.value.status_code == 429
    assert caught.value.headers == {"Retry-After": "61"}
    clock.now = 60.0
    throttle.check_login(request("10.0.0.3"), "a@example.com")


def test_distinct_keys_do_not_grow_memory() -> None:
    limiter = SlidingWindowLimiter(5, clock=Clock(), max_keys=100)
    for i in range(1000):
        assert limiter.check(f"user{i}@example.com") is None
    assert len(limiter) == 100


def test_a_weighted_hit_waits_for_enough_slots() -> None:
    clock = Clock()
    limiter = SlidingWindowLimiter(3, window=60, clock=clock)
    assert limiter.check("k") is None
    clock.now = 10.0
    assert limiter.check("k", 2) is None
    assert limiter.check("k", 2) == pytest.approx(60.0)  # needs the two hits of t=10 to expire


async def test_hashing_runs_off_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    threads: list[int] = []

    def spy(password: str, password_hash: str | None) -> bool:
        threads.append(threading.get_ident())
        return False

    monkeypatch.setattr(security, "verify_password", spy)
    await security.verify_password_in_thread("password-123", None)
    assert threads and threads[0] != threading.get_ident()
