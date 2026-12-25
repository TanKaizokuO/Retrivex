"""Postgres-backed job queue (D2, X-JOB-01).

Every function takes an `AsyncSession` and commits its own transaction (`lock_lease` and
`has_active_job` leave it open). `jobs.locked_by` holds a lease token that is new for every claim,
and a claimant's writes are guarded by `status = 'running' AND locked_by = <token>`, so a claimant
that lost its lease (stale requeue, cancel) cannot overwrite the job's current state.

When a job ends without its handler finishing the work (cancelled, out of attempts, stalled), the
hook registered with `on_abandoned` for its kind settles the domain row in the same transaction.
"""

import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.db.models.job import TERMINAL_STATUSES, Job
from retrivex.ingest.extraction import sanitize_text

log = logging.getLogger(__name__)

DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_STALE_AFTER_SECONDS = 60.0
DEFAULT_BACKOFF_BASE_SECONDS = 2.0
MAX_ERROR_CHARS = 2000
ACTIVE_STATUSES = ("queued", "running")

# (session, job_id, payload, reason); reason is "cancelled", "failed" or "stalled".
AbandonHook = Callable[[AsyncSession, uuid.UUID, dict[str, Any], str], Awaitable[None]]
_ABANDON_HOOKS: dict[str, AbandonHook] = {}


def on_abandoned(kind: str) -> Callable[[AbandonHook], AbandonHook]:
    """Register the hook for a job kind (one per kind). It must not commit."""

    def decorator(func: AbandonHook) -> AbandonHook:
        _ABANDON_HOOKS[kind] = func
        return func

    return decorator


async def _abandon(
    session: AsyncSession, job_id: uuid.UUID, kind: str, payload: dict[str, Any], reason: str
) -> None:
    hook = _ABANDON_HOOKS.get(kind)
    if hook is not None:
        await hook(session, job_id, payload, reason)


async def active_job_id(
    session: AsyncSession,
    kind: str,
    key: str,
    value: str,
    *,
    exclude: uuid.UUID | None = None,
) -> uuid.UUID | None:
    """A queued or running job of `kind` with `payload[key] == value`, or None."""
    stmt = select(Job.id).where(
        Job.kind == kind, Job.status.in_(ACTIVE_STATUSES), Job.payload[key].astext == value
    )
    if exclude is not None:
        stmt = stmt.where(Job.id != exclude)
    return (await session.execute(stmt.limit(1))).scalar_one_or_none()


async def has_active_job(
    session: AsyncSession,
    kind: str,
    key: str,
    value: str,
    *,
    exclude: uuid.UUID | None = None,
) -> bool:
    """Whether a queued or running job of `kind` has `payload[key] == value`."""
    return await active_job_id(session, kind, key, value, exclude=exclude) is not None


def _now() -> datetime:
    return datetime.now(UTC)


def backoff_seconds(attempts: int, base: float) -> float:
    """Delay before the next attempt: `base * 2**(attempts-1)` (attempts already made, >= 1)."""
    return base * 2 ** max(attempts - 1, 0)


async def enqueue(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    kind: str,
    payload: dict[str, Any] | None = None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    run_after: datetime | None = None,
    commit: bool = True,
) -> Job:
    """Create a queued job. Pass `commit=False` to enqueue inside the caller's transaction."""
    job = Job(
        owner_id=owner_id,
        kind=kind,
        payload=payload or {},
        max_attempts=max_attempts,
        run_after=run_after or _now(),
    )
    session.add(job)
    if commit:
        await session.commit()
    else:
        await session.flush()
    return job


async def claim(
    session: AsyncSession,
    lease: str,
    *,
    kinds: Sequence[str] | None = None,
    owner_id: uuid.UUID | None = None,
    only: ColumnElement[bool] | None = None,
) -> Job | None:
    """Atomically take a runnable job (`FOR UPDATE SKIP LOCKED`), or None: the oldest of an owner
    with nothing running, else the oldest, so that one owner's queue does not keep another's job
    waiting while a loop is free. `lease` must be unique to this claim (at most 100
    characters)."""
    now = _now()
    stmt = select(Job).where(Job.status == "queued", Job.run_after <= now)
    if kinds is not None:
        stmt = stmt.where(Job.kind.in_(list(kinds)))
    if owner_id is not None:
        stmt = stmt.where(Job.owner_id == owner_id)
    if only is not None:
        stmt = stmt.where(only)
    busy = select(Job.owner_id).where(Job.status == "running")
    stmt = (
        stmt.order_by(Job.owner_id.in_(busy), Job.run_after, Job.created_at, Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    job = (await session.execute(stmt)).scalar_one_or_none()
    if job is None:
        await session.rollback()
        return None
    job.status = "running"
    job.locked_by = lease
    job.heartbeat_at = now
    job.started_at = job.started_at or now
    job.attempts += 1
    job.error = None
    await session.commit()
    return job


def _held(job_id: uuid.UUID, lease: str) -> tuple[ColumnElement[bool], ...]:
    return (Job.id == job_id, Job.status == "running", Job.locked_by == lease)


async def _guarded_update(
    session: AsyncSession, job_id: uuid.UUID, lease: str, **values: Any
) -> bool:
    stmt = update(Job).where(*_held(job_id, lease)).values(updated_at=_now(), **values)
    result = await session.execute(stmt)
    await session.commit()
    return bool(result.rowcount)  # type: ignore[attr-defined]


async def owns(session: AsyncSession, job_id: uuid.UUID, lease: str) -> bool:
    """Whether `lease` still holds the running job."""
    return (await session.execute(select(Job.id).where(*_held(job_id, lease)))).first() is not None


async def lock_lease(session: AsyncSession, job_id: uuid.UUID, lease: str) -> bool:
    """`owns`, keeping the job row locked until the caller's transaction ends, so that what the
    caller writes next cannot race a cancel or a requeue."""
    stmt = select(Job.id).where(*_held(job_id, lease)).with_for_update()
    return (await session.execute(stmt)).first() is not None


async def heartbeat(session: AsyncSession, job_id: uuid.UUID, lease: str) -> bool:
    """Refresh the lease. False if it no longer holds the running job."""
    return await _guarded_update(session, job_id, lease, heartbeat_at=_now())


async def release(session: AsyncSession, job_id: uuid.UUID, lease: str) -> bool:
    """Put a job its worker is giving up (it is being stopped) back in the queue. The attempt is
    not counted: nothing about the job failed. False if the lease no longer holds it."""
    return await _guarded_update(
        session,
        job_id,
        lease,
        status="queued",
        locked_by=None,
        heartbeat_at=None,
        attempts=func.greatest(Job.attempts - 1, 0),
        progress=0,
        message="Waiting to start again: the worker was stopped",
    )


async def set_progress(
    session: AsyncSession,
    job_id: uuid.UUID,
    lease: str,
    progress: int,
    message: str | None = None,
) -> bool:
    """Record progress (clamped to 0-100) and refresh the lease."""
    values: dict[str, Any] = {"progress": max(0, min(100, int(progress))), "heartbeat_at": _now()}
    if message is not None:
        values["message"] = message
    return await _guarded_update(session, job_id, lease, **values)


async def complete(
    session: AsyncSession,
    job_id: uuid.UUID,
    lease: str,
    result: dict[str, Any] | None = None,
) -> bool:
    """Mark the job completed (progress 100). False if the lease was lost or it was cancelled."""
    return await _guarded_update(
        session,
        job_id,
        lease,
        status="completed",
        result=result,
        progress=100,
        error=None,
        locked_by=None,
        finished_at=_now(),
    )


async def fail(
    session: AsyncSession,
    job_id: uuid.UUID,
    lease: str,
    error: str,
    *,
    retry: bool = True,
    backoff_base: float = DEFAULT_BACKOFF_BASE_SECONDS,
) -> str | None:
    """Record a failure. Returns the new status (`queued` when it will retry, `failed` when the
    attempts are exhausted or `retry` is False), or None if the lease no longer holds the job."""
    error = sanitize_text(error)[:MAX_ERROR_CHARS]
    job = (
        await session.execute(select(Job).where(*_held(job_id, lease)).with_for_update())
    ).scalar_one_or_none()
    if job is None:
        await session.rollback()
        return None
    now = _now()
    job.error = error
    job.locked_by = None
    job.updated_at = now
    if retry and job.attempts < job.max_attempts:
        job.status = "queued"
        job.message = "Retrying after an error"
        job.progress = 0
        job.run_after = now + timedelta(seconds=backoff_seconds(job.attempts, backoff_base))
    else:
        job.status = "failed"
        job.finished_at = now
        await _abandon(session, job.id, job.kind, job.payload, "failed")
    status = job.status
    await session.commit()
    return status


async def cancel(session: AsyncSession, job: Job) -> Job:
    """Cancel a queued or running job. A running handler notices via `is_cancelled`."""
    if job.status not in TERMINAL_STATUSES:
        now = _now()
        result = await session.execute(
            update(Job)
            .where(Job.id == job.id, Job.status.in_(ACTIVE_STATUSES))
            .values(
                status="cancelled",
                locked_by=None,
                finished_at=now,
                updated_at=now,
                message="Cancelled",
            )
        )
        if result.rowcount:  # type: ignore[attr-defined]
            await _abandon(session, job.id, job.kind, job.payload, "cancelled")
        await session.commit()
        await session.refresh(job)
    return job


async def is_cancelled(session: AsyncSession, job_id: uuid.UUID) -> bool:
    status = (
        await session.execute(select(Job.status).where(Job.id == job_id))
    ).scalar_one_or_none()
    # A deleted row (owner removed) is treated like a cancel so handlers stop.
    return status is None or status == "cancelled"


async def requeue_stale(
    session: AsyncSession, *, stale_after_seconds: float = DEFAULT_STALE_AFTER_SECONDS
) -> int:
    """Return running jobs with an old heartbeat to `queued`; jobs out of attempts are failed.

    Returns the number requeued."""
    now = _now()
    cutoff = now - timedelta(seconds=stale_after_seconds)
    stale = (
        (
            await session.execute(
                select(Job)
                .where(Job.status == "running", Job.heartbeat_at < cutoff)
                .with_for_update(skip_locked=True)
            )
        )
        .scalars()
        .all()
    )
    requeued = 0
    for job in stale:
        job.locked_by = None
        job.updated_at = now
        if job.attempts >= job.max_attempts:
            job.status = "failed"
            job.finished_at = now
            job.error = "Worker stopped responding (heartbeat timed out); attempts exhausted"
            await _abandon(session, job.id, job.kind, job.payload, "stalled")
        else:
            job.status = "queued"
            job.run_after = now
            job.message = "Requeued after a worker stopped responding"
            requeued += 1
    await session.commit()
    if stale:
        log.warning("requeued stale jobs", extra={"count": len(stale), "requeued": requeued})
    return requeued
