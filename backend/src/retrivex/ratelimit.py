"""In-process sliding-window rate limiter, per user (X-RL-01, D25).

State lives in the API process: with several uvicorn workers the effective limit is multiplied
by the worker count (documented limitation).
"""

import time
import uuid
from collections import defaultdict, deque
from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Request

from retrivex.auth.deps import current_user
from retrivex.db.models.user import User
from retrivex.errors import AppError, ErrorCode

WINDOW_SECONDS = 60.0


class SlidingWindowLimiter:
    """Allow at most `limit` hits per `window` seconds for each key."""

    def __init__(
        self,
        limit: int,
        window: float = WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if limit <= 0 or window <= 0:
            raise ValueError("limit and window must be positive")
        self.limit = limit
        self.window = window
        self._clock = clock
        self._hits: dict[uuid.UUID, deque[float]] = defaultdict(deque)

    def check(self, key: uuid.UUID) -> float | None:
        """Record a hit. Return None when allowed, else the seconds until a slot frees up."""
        now = self._clock()
        hits = self._hits[key]
        while hits and hits[0] <= now - self.window:
            hits.popleft()
        if len(hits) >= self.limit:
            return max(hits[0] + self.window - now, 0.0)
        hits.append(now)
        return None

    def reset(self) -> None:
        self._hits.clear()


async def limit_model_calls(request: Request, user: Annotated[User, Depends(current_user)]) -> None:
    """Dependency for every model-calling route: 429 `RATE_LIMIT_EXCEEDED` over the limit."""
    check_model_call_limit(request, user)


def check_model_call_limit(request: Request, user: User) -> None:
    """Count one model call for `user`; used directly by routes that only sometimes call a model."""
    limiter: SlidingWindowLimiter = request.app.state.rate_limiter
    retry_after = limiter.check(user.id)
    if retry_after is not None:
        seconds = max(int(retry_after) + 1, 1)
        raise AppError(
            ErrorCode.RATE_LIMIT_EXCEEDED,
            "Rate limit exceeded; try again shortly",
            details={
                "reason": "rate_limited",
                "limit_per_minute": limiter.limit,
                "retry_after_seconds": seconds,
            },
            headers={"Retry-After": str(seconds)},
        )
