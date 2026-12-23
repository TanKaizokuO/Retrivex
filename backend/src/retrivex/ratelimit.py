"""In-process sliding-window rate limiter (X-RL-01, D25): per user for model calls, and per
address or email for sign-in (`auth.throttle`).

State lives in the API process: with several uvicorn workers the effective limit is multiplied
by the worker count (documented limitation).
"""

import time
import uuid
from collections import OrderedDict, deque
from collections.abc import Callable, Hashable
from typing import Annotated

from fastapi import Depends, Request

from retrivex.auth.deps import current_user
from retrivex.db.models.user import User
from retrivex.errors import AppError, ErrorCode
from retrivex.usage import too_large

WINDOW_SECONDS = 60.0
MAX_KEYS = 10_000


class SlidingWindowLimiter:
    """Allow at most `limit` hits per `window` seconds for each key.

    At most `max_keys` keys are remembered; the least recently used one is forgotten first, so
    memory is bounded however many distinct keys arrive.
    """

    def __init__(
        self,
        limit: int,
        window: float = WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        max_keys: int = MAX_KEYS,
    ) -> None:
        if limit <= 0 or window <= 0 or max_keys <= 0:
            raise ValueError("limit, window and max_keys must be positive")
        self.limit = limit
        self.window = window
        self.max_keys = max_keys
        self._clock = clock
        self._hits: OrderedDict[Hashable, deque[float]] = OrderedDict()

    def check(self, key: Hashable, cost: int = 1) -> float | None:
        """Record `cost` hits. Return None when allowed, else the seconds until they would fit
        (nothing is recorded then). A `cost` above `limit` can never fit and is an error."""
        if not 1 <= cost <= self.limit:
            raise ValueError("cost must be between 1 and the limit")
        now = self._clock()
        hits = self._hits.get(key)
        if hits is None:
            hits = self._hits[key] = deque()
            while len(self._hits) > self.max_keys:
                self._hits.popitem(last=False)
        else:
            self._hits.move_to_end(key)
        while hits and hits[0] <= now - self.window:
            hits.popleft()
        over = len(hits) + cost - self.limit
        if over > 0:
            return max(hits[over - 1] + self.window - now, 0.0)
        hits.extend([now] * cost)
        return None

    def __len__(self) -> int:
        return len(self._hits)

    def reset(self) -> None:
        self._hits.clear()


def rate_limited(retry_after: float, message: str, **details: object) -> AppError:
    """The project's 429 with `Retry-After`."""
    seconds = max(int(retry_after) + 1, 1)
    return AppError(
        ErrorCode.RATE_LIMIT_EXCEEDED,
        message,
        details={"reason": "rate_limited", **details, "retry_after_seconds": seconds},
        headers={"Retry-After": str(seconds)},
    )


async def limit_model_calls(request: Request, user: Annotated[User, Depends(current_user)]) -> None:
    """Dependency for every model-calling route: 429 `RATE_LIMIT_EXCEEDED` over the limit."""
    check_model_call_limit(request, user)


async def charge_estimate(request: Request, user: User, calls: int) -> None:
    """For a request about to make about `calls` paid model calls (0 when offline), after it was
    counted once: refuse what can never fit, then count the rest against the minute. The daily cap
    itself is charged call by call (`usage`); here it only rejects what could not finish."""
    if calls <= 0:
        return
    limiter: SlidingWindowLimiter = request.app.state.rate_limiter
    if calls > limiter.limit:
        raise too_large(calls, limiter.limit, "per-minute")
    await request.app.state.usage.require(user.id, calls)
    if calls > 1:
        _charge(limiter, user.id, calls - 1)


def check_model_call_limit(request: Request, user: User) -> None:
    """Count one model call for `user`; used directly by routes that only sometimes call a model."""
    limiter: SlidingWindowLimiter = request.app.state.rate_limiter
    _charge(limiter, user.id, 1)


def _charge(limiter: SlidingWindowLimiter, user_id: uuid.UUID, calls: int) -> None:
    retry_after = limiter.check(user_id, calls)
    if retry_after is not None:
        raise rate_limited(
            retry_after,
            "Rate limit exceeded; try again shortly",
            limit_per_minute=limiter.limit,
        )
