"""Throttle for the anonymous, password-hashing routes: login and register.

Every attempt counts, successful or not, and a refused one is refused before any hashing. Login
is limited by client address and by email; the email window is one minute, so a stranger who
spends an address's allowance locks its owner out only while still sending, and for under a
minute afterwards. State is in memory, per API process, and bounded (`SlidingWindowLimiter`).
"""

import ipaddress
import time
from collections.abc import Callable

from fastapi import Request

from retrivex.config import Settings
from retrivex.ratelimit import SlidingWindowLimiter, rate_limited

LOGIN_WINDOW_SECONDS = 60.0
REGISTER_WINDOW_SECONDS = 3600.0
_MESSAGE = "Too many attempts; try again shortly"


def client_address(request: Request, *, trusted_proxy: bool) -> str:
    """The address to throttle. `X-Forwarded-For` is read only behind a trusted proxy, and only
    its last entry (the one that proxy appended). IPv6 clients are grouped by /64."""
    address = request.client.host if request.client else "unknown"
    if trusted_proxy:
        forwarded = ",".join(request.headers.getlist("x-forwarded-for")).split(",")[-1].strip()
        if _parse(forwarded) is not None:
            address = forwarded
    parsed = _parse(address)
    if isinstance(parsed, ipaddress.IPv6Address):
        if parsed.ipv4_mapped is not None:
            return str(parsed.ipv4_mapped)
        return str(ipaddress.ip_network((int(parsed) >> 64 << 64, 64)))
    return address


def _parse(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


class AuthThrottle:
    def __init__(self, settings: Settings, clock: Callable[[], float] = time.monotonic) -> None:
        self._trusted_proxy = settings.trusted_proxy
        self.login_address = SlidingWindowLimiter(
            settings.login_rate_limit_per_ip, LOGIN_WINDOW_SECONDS, clock
        )
        self.login_email = SlidingWindowLimiter(
            settings.login_rate_limit_per_email, LOGIN_WINDOW_SECONDS, clock
        )
        self.register_address = SlidingWindowLimiter(
            settings.register_rate_limit_per_ip_per_hour, REGISTER_WINDOW_SECONDS, clock
        )

    def check_login(self, request: Request, email: str) -> None:
        # Address first: an address over its limit adds nothing to the per-email table.
        address = client_address(request, trusted_proxy=self._trusted_proxy)
        self._check(self.login_address, address)
        self._check(self.login_email, email)

    def check_register(self, request: Request) -> None:
        address = client_address(request, trusted_proxy=self._trusted_proxy)
        self._check(self.register_address, address)

    def _check(self, limiter: SlidingWindowLimiter, key: str) -> None:
        retry_after = limiter.check(key)
        if retry_after is not None:
            raise rate_limited(retry_after, _MESSAGE)
