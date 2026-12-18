"""Retry helpers for calls to the Acme Vector Store client.

The helpers wrap a callable and run it again when it raises a retryable error. Delays grow
exponentially and carry random jitter so that many clients do not retry in lockstep.
"""

import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TypeVar

T = TypeVar("T")

DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_BASE_DELAY = 0.5
DEFAULT_MAX_DELAY = 30.0


class RetryExhaustedError(Exception):
    """Raised when every attempt failed. The last error is chained as the cause."""

    def __init__(self, attempts: int) -> None:
        super().__init__(f"gave up after {attempts} attempts")
        self.attempts = attempts


@dataclass(frozen=True)
class RetryPolicy:
    """How often and how long to retry."""

    max_attempts: int = DEFAULT_MAX_ATTEMPTS
    base_delay: float = DEFAULT_BASE_DELAY
    max_delay: float = DEFAULT_MAX_DELAY
    retry_on: tuple[type[BaseException], ...] = field(default=(ConnectionError, TimeoutError))

    def delay_for(self, attempt: int) -> float:
        """Seconds to sleep after the given failed attempt (1-based), with full jitter."""
        ceiling = min(self.max_delay, self.base_delay * 2 ** (attempt - 1))
        return random.uniform(0, ceiling)


def retry(
    func: Callable[[], T],
    policy: RetryPolicy | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Call `func` until it returns, retrying errors listed in `policy.retry_on`."""
    policy = policy or RetryPolicy()
    last_error: BaseException | None = None
    for attempt in range(1, policy.max_attempts + 1):
        try:
            return func()
        except policy.retry_on as error:
            last_error = error
            if attempt == policy.max_attempts:
                break
            sleep(policy.delay_for(attempt))
    raise RetryExhaustedError(policy.max_attempts) from last_error


def is_retryable_status(status: int) -> bool:
    """Only throttling and server-side failures are worth another try."""
    return status == 429 or 500 <= status < 600
