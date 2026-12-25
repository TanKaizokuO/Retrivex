"""Job handlers registry and the asyncio worker (X-JOB-01).

Handlers are `async def handler(ctx: JobContext) -> dict | None` registered with `@register(kind)`.
They should call `await ctx.raise_if_cancelled()` (or `ctx.is_cancelled()`) between units of work.
A handler whose lease is lost (another claimant may be running the job) is aborted.

A worker that is stopped cancels its handlers and puts their jobs back in the queue, so a handler
must be able to start again after stopping at any point.
"""

import asyncio
import contextlib
import logging
import os
import socket
import uuid
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from retrivex import isolation
from retrivex.config import Settings
from retrivex.jobs import queue
from retrivex.providers.metering import reset_meter, set_meter
from retrivex.safe_errors import describe_database_error, is_database_error
from retrivex.usage import UsageLedger

log = logging.getLogger(__name__)

# How long `stop` waits for the handlers it cancelled; under the compose grace period.
STOP_GRACE_SECONDS = 10.0

SessionMaker = async_sessionmaker[AsyncSession]


class JobCancelledError(Exception):
    """Raised by `JobContext.raise_if_cancelled` when the job was cancelled or its lease lost."""


@dataclass
class JobContext:
    """What a handler gets: the job data plus progress, cancel and DB helpers."""

    job_id: uuid.UUID
    owner_id: uuid.UUID
    kind: str
    payload: dict[str, Any]
    attempt: int
    lease: str  # unique to this claim; guards every write that updates or finishes the job
    sessionmaker: SessionMaker
    settings: Settings

    async def set_progress(self, progress: int, message: str | None = None) -> None:
        async with self.sessionmaker() as session:
            await queue.set_progress(session, self.job_id, self.lease, progress, message)

    async def is_cancelled(self) -> bool:
        """True once this claim no longer holds the job: cancelled, requeued or deleted."""
        async with self.sessionmaker() as session:
            return not await queue.owns(session, self.job_id, self.lease)

    async def raise_if_cancelled(self) -> None:
        if await self.is_cancelled():
            raise JobCancelledError(str(self.job_id))

    async def abort_on_cancel[T](self, work: Coroutine[Any, Any, T]) -> T:
        """Await `work`, cancelling it (and raising `JobCancelledError`) once the job is
        cancelled. For long steps that cannot call `raise_if_cancelled` themselves. A check that
        fails to reach the database is logged and made again."""
        task = asyncio.create_task(work)
        poll = self.settings.job_poll_interval_seconds
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=poll)
                if done:
                    return task.result()
                try:
                    await self.raise_if_cancelled()
                except (SQLAlchemyError, OSError) as exc:  # as the heartbeat does: ask again
                    log.warning("cancel check failed", extra={"error_type": type(exc).__name__})
        finally:
            if not task.done():
                task.cancel()
                await asyncio.wait({task})


Handler = Callable[[JobContext], Awaitable[dict[str, Any] | None]]
HANDLERS: dict[str, Handler] = {}


def register(kind: str) -> Callable[[Handler], Handler]:
    """Register a handler for a job kind (one handler per kind)."""

    def decorator(func: Handler) -> Handler:
        if kind in HANDLERS and HANDLERS[kind] is not func:
            raise ValueError(f"A handler is already registered for job kind {kind!r}")
        HANDLERS[kind] = func
        return func

    return decorator


@register("noop")
async def _noop(ctx: JobContext) -> dict[str, Any] | None:
    """Built-in handler that does nothing; useful to smoke-test a worker."""
    await ctx.set_progress(100, "Done")
    return {"ok": True}


def _default_worker_id() -> str:
    return f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"


class Worker:
    """Claims and runs jobs: `start()` in the background, `run_until_idle()` for tests."""

    def __init__(
        self,
        sessionmaker: SessionMaker,
        settings: Settings,
        *,
        worker_id: str | None = None,
        handlers: dict[str, Handler] | None = None,
        ledger: UsageLedger | None = None,
        owner_id: uuid.UUID | None = None,  # claim only this user's jobs (the demo seed)
        only: ColumnElement[bool] | None = None,  # claim only jobs that match (the demo seed)
    ) -> None:
        self.sessionmaker = sessionmaker
        self.settings = settings
        self.owner_id = owner_id
        self.only = only
        self.ledger = ledger or UsageLedger(sessionmaker, settings.daily_model_call_cap)
        self.worker_id = worker_id or _default_worker_id()
        self.handlers = handlers if handlers is not None else HANDLERS
        self._tasks: list[asyncio.Task[None]] = []
        self._running: set[asyncio.Future[Any]] = set()  # handlers now being run
        self._stopping = asyncio.Event()

    # -- running one job ---------------------------------------------------------------------

    async def run_one(self) -> bool:
        """Claim and run a single job. False when nothing was runnable."""
        # The worker id alone is shared by every loop; the lease must tell claims apart.
        lease = f"{self.worker_id[:67]}:{uuid.uuid4().hex}"
        async with self.sessionmaker() as session:
            job = await queue.claim(session, lease, owner_id=self.owner_id, only=self.only)
        if job is None:
            return False
        await self._execute(
            JobContext(
                job_id=job.id,
                owner_id=job.owner_id,
                kind=job.kind,
                payload=dict(job.payload),
                attempt=job.attempts,
                lease=lease,
                sessionmaker=self.sessionmaker,
                settings=self.settings,
            )
        )
        return True

    async def _execute(self, ctx: JobContext) -> None:
        handler = self.handlers.get(ctx.kind)
        if handler is None:
            await self._record_failure(
                ctx, f"No handler registered for job kind {ctx.kind!r}", retry=False
            )
            return
        lost = asyncio.Event()
        # The task copies the context, so the job's model calls count against its owner, and its
        # text work takes the owner's turn without giving up.
        isolation.set_caller(ctx.owner_id, wait_seconds=None)
        token = set_meter(self.ledger.meter(ctx.owner_id))
        running = asyncio.ensure_future(handler(ctx))
        reset_meter(token)
        beat = asyncio.create_task(self._heartbeat_loop(ctx, running, lost))
        self._running.add(running)
        if self._tasks and self._stopping.is_set():
            running.cancel()  # claimed just as the stop came
        try:
            result = await running
        except JobCancelledError:
            log.info("job cancelled", extra={"job_id": str(ctx.job_id), "kind": ctx.kind})
        except asyncio.CancelledError:
            current = asyncio.current_task()
            outer = current is not None and current.cancelling() > 0  # this loop, not only the job
            if lost.is_set() and not outer:
                log.warning("job lease lost, handler aborted", extra={"job_id": str(ctx.job_id)})
            else:
                await self._release(ctx)
                if outer:
                    raise
        except Exception as exc:  # handler code is arbitrary; the failure is recorded on the job
            if self._stopping.is_set() and running.cancelling():
                await self._release(ctx)  # the failure came of the cancellation
                return
            log.warning(
                "job handler failed",
                extra={
                    "job_id": str(ctx.job_id),
                    "kind": ctx.kind,
                    "attempt": ctx.attempt,
                    "error_type": type(exc).__name__,
                },
            )
            # A database error quotes its values, which can hold document text.
            error = (
                describe_database_error(exc)
                if is_database_error(exc)
                else f"{type(exc).__name__}: {exc}"
            )
            await self._record_failure(ctx, error)
        else:
            async with self.sessionmaker() as session:
                done = await queue.complete(session, ctx.job_id, ctx.lease, result)
            if not done:
                log.info("job result discarded", extra={"job_id": str(ctx.job_id)})
        finally:
            self._running.discard(running)
            beat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await beat

    async def _release(self, ctx: JobContext) -> None:
        """Return the job to the queue. A further cancel does not interrupt the write; if the
        database is not there, the lease expires and `requeue_stale` returns the job."""

        async def write() -> None:
            try:
                async with self.sessionmaker() as session:
                    if await queue.release(session, ctx.job_id, ctx.lease):
                        log.info("job requeued", extra={"job_id": str(ctx.job_id)})
            except (SQLAlchemyError, OSError) as exc:
                log.warning("job not requeued", extra={"error_type": type(exc).__name__})

        writing = asyncio.ensure_future(write())
        cancelled = False
        while not writing.done():
            try:
                await asyncio.shield(writing)
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError

    async def _record_failure(self, ctx: JobContext, error: str, *, retry: bool = True) -> None:
        async with self.sessionmaker() as session:
            await queue.fail(
                session,
                ctx.job_id,
                ctx.lease,
                error,
                retry=retry,
                backoff_base=self.settings.job_backoff_base_seconds,
            )

    async def _heartbeat_loop(
        self, ctx: JobContext, running: "asyncio.Future[Any]", lost: asyncio.Event
    ) -> None:
        interval = self.settings.job_heartbeat_interval_seconds
        while True:
            await asyncio.sleep(interval)
            try:
                async with self.sessionmaker() as session:
                    if await queue.heartbeat(session, ctx.job_id, ctx.lease):
                        continue
                    # After a cancel the handler stops at its own checkpoint and tidies up.
                    if await queue.is_cancelled(session, ctx.job_id):
                        continue
            except (SQLAlchemyError, OSError) as exc:
                log.warning("heartbeat failed", extra={"error_type": type(exc).__name__})
                continue
            lost.set()
            running.cancel()
            return

    # -- test helper -------------------------------------------------------------------------

    async def run_until_idle(self, *, max_jobs: int = 1000) -> int:
        """Run jobs one after another until none is runnable now. Returns how many ran."""
        ran = 0
        while ran < max_jobs and not self._stopping.is_set() and await self.run_one():
            ran += 1
        return ran

    # -- background loop ---------------------------------------------------------------------

    async def requeue_stale(self) -> int:
        async with self.sessionmaker() as session:
            return await queue.requeue_stale(
                session, stale_after_seconds=self.settings.job_stale_after_seconds
            )

    async def _loop(self) -> None:
        poll = self.settings.job_poll_interval_seconds
        while not self._stopping.is_set():
            try:
                ran = await self.run_one()
            except (SQLAlchemyError, OSError) as exc:
                log.warning("worker database error", extra={"error_type": type(exc).__name__})
                ran = False
            if not ran:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._stopping.wait(), timeout=poll)

    async def _maintenance_loop(self) -> None:
        interval = max(self.settings.job_stale_after_seconds / 2, 1.0)
        while not self._stopping.is_set():
            try:
                await self.requeue_stale()
            except (SQLAlchemyError, OSError) as exc:
                log.warning("stale requeue failed", extra={"error_type": type(exc).__name__})
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stopping.wait(), timeout=interval)

    def start(self, concurrency: int | None = None) -> None:
        """Start the maintenance loop and `concurrency` worker loops as background tasks."""
        if self._tasks:
            return
        count = concurrency or self.settings.worker_concurrency
        self._tasks = [asyncio.create_task(self._maintenance_loop())]
        self._tasks += [asyncio.create_task(self._loop()) for _ in range(count)]
        log.info("worker started", extra={"worker_id": self.worker_id, "concurrency": count})

    def request_stop(self) -> None:
        """Claim nothing more and cancel what runs, which requeues it. Safe in a signal handler
        of the event loop."""
        self._stopping.set()
        for running in list(self._running):
            running.cancel()

    async def stop(self) -> None:
        """`request_stop`, then wait for the loops; one that does not end is cancelled."""
        self.request_stop()
        if self._tasks:
            _, pending = await asyncio.wait(self._tasks, timeout=STOP_GRACE_SECONDS)
            for task in pending:
                task.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        self._stopping.clear()

    async def run_forever(self, concurrency: int | None = None) -> None:
        """Run until `request_stop` or until the surrounding task is cancelled (the standalone
        `retrivex worker`)."""
        await self.requeue_stale()
        self.start(concurrency)
        try:
            await asyncio.gather(*self._tasks)
        finally:
            await self.stop()
