"""The per-user limits on paid model calls: the errors they raise, the daily cap (kept in Postgres
so that it survives a restart) and the meter of one request, which counts each call as it is made.

The daily cap has no table of its own: there is one finished `jobs` row per user and UTC day, with a
fixed id, whose result holds the count. The job list leaves these rows out. A charge is one atomic
upsert that refuses to pass the cap, so concurrent requests cannot overshoot it.
"""

import asyncio
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol

from sqlalchemy import Integer, cast, func, literal_column, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from retrivex.db.models.job import Job
from retrivex.db.models.user import utcnow
from retrivex.errors import AppError, ErrorCode
from retrivex.providers.metering import Charge

USAGE_KIND = "usage.model_calls"
_NAMESPACE = uuid.UUID("6f1c6a52-64f4-4d8b-9a0e-3b1f6f0c9a11")
_CONNECTIONS = 4


def too_large(calls: int, limit: int, period: str) -> AppError:
    """A request that could never fit: 400, not a 429 that would be retried forever."""
    return AppError(
        ErrorCode.BAD_REQUEST,
        f"This request needs about {calls} model calls (not counting retries) but the {period} "
        f"allowance is {limit}; send a smaller request",
        details={
            "reason": "request_too_large_for_limit",
            "period": period,
            "estimated_calls": calls,
            "limit": limit,
        },
    )


def rate_limited(retry_after: float, message: str, **details: object) -> AppError:
    """The project's 429 with `Retry-After`."""
    seconds = max(int(retry_after) + 1, 1)
    return AppError(
        ErrorCode.RATE_LIMIT_EXCEEDED,
        message,
        details={"reason": "rate_limited", **details, "retry_after_seconds": seconds},
        headers={"Retry-After": str(seconds)},
    )


def cap_reached(cap: int, used: int, now: datetime) -> AppError:
    midnight = datetime.combine(now.date() + timedelta(days=1), datetime.min.time(), UTC)
    seconds = max(int((midnight - now).total_seconds()), 1)
    return AppError(
        ErrorCode.RATE_LIMIT_EXCEEDED,
        f"Daily model-call cap reached ({used} of {cap} used); it resets at 00:00 UTC",
        details={
            "reason": "daily_model_call_cap",
            "limit_per_day": cap,
            "used": used,
            "retry_after_seconds": seconds,
        },
        headers={"Retry-After": str(seconds)},
    )


class UsageLedger:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        cap: int,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.sessionmaker = sessionmaker
        self.cap = cap
        self.clock = clock
        self._gate = asyncio.Semaphore(_CONNECTIONS)

    @staticmethod
    def _row_id(user_id: uuid.UUID, now: datetime) -> uuid.UUID:
        return uuid.uuid5(_NAMESPACE, f"{user_id}:{now.astimezone(UTC).date().isoformat()}")

    async def used(self, user_id: uuid.UUID) -> int:
        stmt = select(Job.result).where(Job.id == self._row_id(user_id, self.clock()))
        async with self._gate, self.sessionmaker() as session:
            result = (await session.execute(stmt)).scalar_one_or_none()
        return int(result["calls"]) if result else 0

    async def require(self, user_id: uuid.UUID, calls: int) -> None:
        """Refuse work that cannot fit in what is left of today. Records nothing."""
        if calls <= 0:
            return
        if calls > self.cap:
            raise too_large(calls, self.cap, "daily")
        used = await self.used(user_id)
        if used + calls > self.cap:
            raise cap_reached(self.cap, used, self.clock())

    async def charge(self, user_id: uuid.UUID, calls: int) -> None:
        """Count `calls`, or raise without counting when they would pass the cap."""
        now = self.clock()
        if calls > self.cap:
            raise cap_reached(self.cap, await self.used(user_id), now)
        table = Job.__table__
        total = cast(table.c.result["calls"].astext, Integer) + calls
        stmt = (
            insert(Job)
            .values(
                id=self._row_id(user_id, now),
                owner_id=user_id,
                kind=USAGE_KIND,
                status="completed",
                payload={"day": now.astimezone(UTC).date().isoformat()},
                result={"calls": calls},
                progress=100,
                max_attempts=1,
                finished_at=now,
            )
            .on_conflict_do_update(
                index_elements=[table.c.id],
                set_={
                    "result": func.jsonb_build_object(literal_column("'calls'"), total),
                    "updated_at": now,
                },
                where=total <= self.cap,
            )
            .returning(table.c.id)
        )
        async with self._gate, self.sessionmaker() as session:
            stored = (await session.execute(stmt)).first()
            await session.commit()
        if stored is None:
            raise cap_reached(self.cap, await self.used(user_id), now)

    def meter(self, user_id: uuid.UUID) -> Charge:
        """The charge hook for `user_id`; usable from worker threads with their own event loop."""
        home = asyncio.get_running_loop()

        async def charge(calls: int) -> None:
            if asyncio.get_running_loop() is home:
                await self.charge(user_id, calls)
            else:
                future = asyncio.run_coroutine_threadsafe(self.charge(user_id, calls), home)
                await asyncio.wrap_future(future)

        return charge


class MinuteLimiter(Protocol):
    """What the meter needs of `ratelimit.SlidingWindowLimiter`."""

    limit: int

    def check(self, key: uuid.UUID, cost: int = 1) -> float | None: ...


class RequestMeter:
    """The charge hook of one HTTP request: every paid call takes a place in the user's minute as
    it is made, then is charged to the day. So neither limit depends on an estimate being right.

    A route may `reserve` the calls it expects, to refuse early; the calls it then makes use
    those places up first. Once a call is refused the request can send nothing more.
    """

    def __init__(self, daily: Charge, limiter: MinuteLimiter, user_id: uuid.UUID) -> None:
        self._daily = daily
        self._limiter = limiter
        self._user_id = user_id
        self._reserved = 0  # places taken ahead of the calls that will use them
        self._sent = 0
        self._refused: AppError | None = None

    def reserve(self, calls: int) -> None:
        """Take `calls` places in the minute now; the 429 when they do not fit."""
        retry_after = self._limiter.check(self._user_id, calls)
        if retry_after is not None:
            raise rate_limited(
                retry_after,
                "Rate limit exceeded; try again shortly",
                limit_per_minute=self._limiter.limit,
            )
        self._reserved += calls

    async def __call__(self, calls: int) -> None:
        if self._refused is not None:
            raise self._refused
        extra = calls - self._reserved
        try:
            if extra > 0:
                if self._sent + calls > self._limiter.limit:  # waiting would not help
                    raise too_large(self._sent + calls, self._limiter.limit, "per-minute")
                self.reserve(extra)
            self._reserved -= calls
            self._sent += calls
            await self._daily(calls)
        except AppError as exc:
            self._refused = exc
            raise
