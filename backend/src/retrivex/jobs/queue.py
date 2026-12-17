"""Postgres-backed job queue (D2, X-JOB-01).

Every function takes an `AsyncSession` and commits its own transaction. State changes made by a
worker are guarded by `status = 'running' AND locked_by = <worker>`, so a worker that lost its
lease (stale requeue, cancel) cannot overwrite the job's current state.
"""

import logging
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.db.models.job import TERMINAL_STATUSES, Job

log = logging.getLogger(__name__)

DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_STALE_AFTER_SECONDS = 60.0
DEFAULT_BACKOFF_BASE_SECONDS = 2.0
MAX_ERROR_CHARS = 2000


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
    session: AsyncSession, worker_id: str, *, kinds: Sequence[str] | None = None
) -> Job | None:
    """Atomically take the oldest runnable job (`FOR UPDATE SKIP LOCKED`), or None."""
    now = _now()
    stmt = select(Job).where(Job.status == "queued", Job.run_after <= now)
    if kinds is not None:
        stmt = stmt.where(Job.kind.in_(list(kinds)))
    stmt = (
        stmt.order_by(Job.run_after, Job.created_at, Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    job = (await session.execute(stmt)).scalar_one_or_none()
    if job is None:
        await session.rollback()
        return None
    job.status = "running"
    job.locked_by = worker_id
    job.heartbeat_at = now
    job.started_at = job.started_at or now
    job.attempts += 1
    job.error = None
    await session.commit()
    return job


async def _guarded_update(
    session: AsyncSession, job_id: uuid.UUID, worker_id: str, **values: Any
) -> bool:
    stmt = (
        update(Job)
        .where(Job.id == job_id, Job.status == "running", Job.locked_by == worker_id)
        .values(updated_at=_now(), **values)
    )
    result = await session.execute(stmt)
    await session.commit()
    return bool(result.rowcount)  # type: ignore[attr-defined]


async def heartbeat(session: AsyncSession, job_id: uuid.UUID, worker_id: str) -> bool:
    """Refresh the lease. False if the worker no longer owns the running job."""
    return await _guarded_update(session, job_id, worker_id, heartbeat_at=_now())


async def set_progress(
    session: AsyncSession,
    job_id: uuid.UUID,
    worker_id: str,
    progress: int,
    message: str | None = None,
) -> bool:
    """Record progress (clamped to 0-100) and refresh the lease."""
    values: dict[str, Any] = {"progress": max(0, min(100, int(progress))), "heartbeat_at": _now()}
    if message is not None:
        values["message"] = message
    return await _guarded_update(session, job_id, worker_id, **values)


async def complete(
    session: AsyncSession,
    job_id: uuid.UUID,
    worker_id: str,
    result: dict[str, Any] | None = None,
) -> bool:
    """Mark the job completed (progress 100). False if the lease was lost or it was cancelled."""
    return await _guarded_update(
        session,
        job_id,
        worker_id,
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
    worker_id: str,
    error: str,
    *,
    retry: bool = True,
    backoff_base: float = DEFAULT_BACKOFF_BASE_SECONDS,
) -> str | None:
    """Record a failure. Returns the new status (`queued` when it will retry, `failed` when the
    attempts are exhausted or `retry` is False), or None if the worker no longer owns the job."""
    error = error[:MAX_ERROR_CHARS]
    row = (
        await session.execute(
            select(Job.attempts, Job.max_attempts).where(
                Job.id == job_id, Job.status == "running", Job.locked_by == worker_id
            )
        )
    ).one_or_none()
    if row is None:
        await session.rollback()
        return None
    attempts, max_attempts = row
    if retry and attempts < max_attempts:
        ok = await _guarded_update(
            session,
            job_id,
            worker_id,
            status="queued",
            error=error,
            message="Retrying after an error",
            progress=0,
            locked_by=None,
            run_after=_now() + timedelta(seconds=backoff_seconds(attempts, backoff_base)),
        )
        return "queued" if ok else None
    ok = await _guarded_update(
        session,
        job_id,
        worker_id,
        status="failed",
        error=error,
        locked_by=None,
        finished_at=_now(),
    )
    return "failed" if ok else None


async def cancel(session: AsyncSession, job: Job) -> Job:
    """Cancel a queued or running job. A running handler notices via `is_cancelled`."""
    if job.status not in TERMINAL_STATUSES:
        now = _now()
        await session.execute(
            update(Job)
            .where(Job.id == job.id, Job.status.in_(("queued", "running")))
            .values(
                status="cancelled",
                locked_by=None,
                finished_at=now,
                updated_at=now,
                message="Cancelled",
            )
        )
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
        else:
            job.status = "queued"
            job.run_after = now
            job.message = "Requeued after a worker stopped responding"
            requeued += 1
    await session.commit()
    if stale:
        log.warning("requeued stale jobs", extra={"count": len(stale), "requeued": requeued})
    return requeued
