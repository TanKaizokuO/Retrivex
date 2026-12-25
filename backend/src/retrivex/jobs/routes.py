"""Job status, listing, cancel and the SSE progress channel under /api/v1/jobs (F-PRJ-13)."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import Text, cast, func, literal_column, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql import ColumnElement

from retrivex.auth.deps import CurrentUser, DbSession, current_user, owned_or_404
from retrivex.db.models.job import JOB_STATUSES, TERMINAL_STATUSES, Job
from retrivex.errors import AppError, ErrorCode
from retrivex.jobs import queue
from retrivex.schemas.common import Page
from retrivex.schemas.jobs import JobOut
from retrivex.usage import USAGE_KIND

router = APIRouter(prefix="/jobs", tags=["jobs"], dependencies=[Depends(current_user)])

EVENT_POLL_SECONDS = 0.5
KEEPALIVE_SECONDS = 15.0
LISTED_VALUE_BYTES = 1024  # of one payload value in the job list, as JSON text


class _ListParams:
    def __init__(
        self,
        page: Annotated[int, Query(ge=1)] = 1,
        per_page: Annotated[int, Query(ge=1, le=100)] = 20,
        kind: Annotated[str | None, Query(max_length=100)] = None,
        status: str | None = None,
    ) -> None:
        if status is not None and status not in JOB_STATUSES:
            raise AppError(
                ErrorCode.BAD_REQUEST,
                "Invalid job status",
                details={"allowed": list(JOB_STATUSES)},
            )
        self.page = page
        self.per_page = per_page
        self.kind = kind
        self.status = status


def _small_payload() -> ColumnElement[Any]:
    """The payload's scalar values of at most `LISTED_VALUE_BYTES` (`project_id` is one)."""
    entry = func.jsonb_each(Job.payload).table_valued("key", "value").alias("entry")
    kept = func.jsonb_object_agg(entry.c.key, entry.c.value, type_=JSONB)
    empty: ColumnElement[Any] = literal_column("'{}'::jsonb")
    return (
        select(func.coalesce(kept, empty, type_=JSONB))
        .select_from(entry)
        .where(
            func.jsonb_typeof(entry.c.value).not_in(("object", "array")),
            func.octet_length(cast(entry.c.value, Text)) <= LISTED_VALUE_BYTES,
        )
        .correlate(Job)
        .scalar_subquery()
    )


@router.get("", response_model=Page[JobOut])
async def list_jobs(
    user: CurrentUser, session: DbSession, params: Annotated[_ListParams, Depends()]
) -> Page[JobOut]:
    """The caller's jobs, newest first, optionally filtered by `kind` and `status`.

    Large values are left out here: `result` is null and `payload` keeps only its small scalar
    values. `GET /jobs/{job_id}` has both in full."""
    conditions = [Job.owner_id == user.id, Job.kind != USAGE_KIND]
    if params.kind is not None:
        conditions.append(Job.kind == params.kind)
    if params.status is not None:
        conditions.append(Job.status == params.status)
    total = (
        await session.execute(select(func.count()).select_from(Job).where(*conditions))
    ).scalar_one()
    columns = [c for c in Job.__table__.c if c.name not in ("payload", "result")]
    rows = (
        await session.execute(
            select(
                *columns,
                _small_payload().label("payload"),
                literal_column("NULL::jsonb").label("result"),
            )
            .where(*conditions)
            .order_by(Job.created_at.desc(), Job.id)
            .limit(params.per_page)
            .offset((params.page - 1) * params.per_page)
        )
    ).all()
    return Page[JobOut](
        items=[JobOut.model_validate(j) for j in rows],
        total=total,
        page=params.page,
        per_page=params.per_page,
    )


@router.get("/{job_id}", response_model=JobOut)
async def get_job(job_id: uuid.UUID, user: CurrentUser, session: DbSession) -> Job:
    return await owned_or_404(session, Job, job_id, user, resource="job")


@router.post("/{job_id}/cancel", response_model=JobOut)
async def cancel_job(job_id: uuid.UUID, user: CurrentUser, session: DbSession) -> Job:
    """Cancel a queued or running job (idempotent). Completed or failed jobs return 400."""
    job = await owned_or_404(session, Job, job_id, user, resource="job")
    if job.status in ("completed", "failed"):
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"Job already {job.status}",
            details={"status": job.status},
        )
    return await queue.cancel(session, job)


def _snapshot(job: Job) -> dict[str, Any]:
    data: dict[str, Any] = {
        "job_id": str(job.id),
        "kind": job.kind,
        "status": job.status,
        "progress": job.progress,
        "message": job.message,
    }
    if job.status == "failed":
        data["error"] = job.error
    if job.status == "completed":
        data["result"] = job.result
    return data


def _frame(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


async def _event_stream(
    request: Request,
    sessionmaker: async_sessionmaker[AsyncSession],
    job_id: uuid.UUID,
    poll_seconds: float,
) -> AsyncIterator[str]:
    """`progress` whenever (status, progress, message) changes, then one terminal event."""
    last: tuple[str, int, str | None] | None = None
    idle = 0.0
    while True:
        async with sessionmaker() as session:
            job = (await session.execute(select(Job).where(Job.id == job_id))).scalar_one_or_none()
        if job is None:  # deleted along with its owner
            yield _frame(
                "failed", {"job_id": str(job_id), "status": "failed", "error": "Job removed"}
            )
            return
        if job.status in TERMINAL_STATUSES:
            yield _frame(job.status, _snapshot(job))
            return
        key = (job.status, job.progress, job.message)
        if key != last:
            last = key
            idle = 0.0
            yield _frame("progress", _snapshot(job))
        elif idle >= KEEPALIVE_SECONDS:
            idle = 0.0
            yield ": keepalive\n\n"
        await asyncio.sleep(poll_seconds)
        idle += poll_seconds
        if await request.is_disconnected():
            return


@router.get("/{job_id}/events")
async def job_events(
    job_id: uuid.UUID, request: Request, user: CurrentUser, session: DbSession
) -> StreamingResponse:
    """Server-sent events for one job. Subscribing late still yields the current state and the
    final event; the stream closes on a terminal state or when the client disconnects."""
    await owned_or_404(session, Job, job_id, user, resource="job")
    await session.close()  # do not hold a connection for the lifetime of the stream
    sessionmaker: async_sessionmaker[AsyncSession] = request.app.state.sessionmaker
    return StreamingResponse(
        _event_stream(request, sessionmaker, job_id, EVENT_POLL_SECONDS),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
