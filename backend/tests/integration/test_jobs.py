"""Durable job queue: claim, retry, stale requeue, cancel, ownership. covers: X-JOB-01"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import text

from retrivex.cli import app as cli_app
from retrivex.config import get_settings
from retrivex.jobs import queue
from retrivex.jobs.worker import JobContext

J = "/api/v1/jobs"


async def _enqueue(app: FastAPI, owner: str, kind: str = "noop", **kw: Any) -> uuid.UUID:
    async with app.state.sessionmaker() as session:
        job = await queue.enqueue(session, owner_id=uuid.UUID(owner), kind=kind, **kw)
        return job.id


async def _row(app: FastAPI, job_id: uuid.UUID) -> dict[str, Any]:
    async with app.state.sessionmaker() as session:
        res = await session.execute(text("SELECT * FROM jobs WHERE id = :i"), {"i": job_id})
        return dict(res.mappings().one())


async def test_noop_job_completes(client: httpx.AsyncClient, app, signup, user_id_of, make_worker):  # type: ignore[no-untyped-def]
    h = await signup()
    jid = await _enqueue(app, await user_id_of(h), payload={"a": 1})
    got = (await client.get(f"{J}/{jid}", headers=h)).json()
    assert got["status"] == "queued" and got["progress"] == 0 and got["attempts"] == 0

    from retrivex.jobs.worker import HANDLERS

    assert await make_worker(HANDLERS).run_until_idle() == 1
    done = (await client.get(f"{J}/{jid}", headers=h)).json()
    assert done["status"] == "completed"
    assert done["progress"] == 100
    assert done["result"] == {"ok": True}
    assert done["attempts"] == 1
    assert done["payload"] == {"a": 1}
    assert done["finished_at"] is not None and done["error"] is None


async def test_failing_handler_retries_then_fails_with_error_text(  # type: ignore[no-untyped-def]
    client, app, signup, user_id_of, make_worker
) -> None:
    h = await signup()
    calls: list[int] = []

    async def boom(ctx: JobContext) -> dict[str, Any] | None:
        calls.append(ctx.attempt)
        raise RuntimeError("kaboom: bad input")

    jid = await _enqueue(app, await user_id_of(h), "boom")
    assert await make_worker({"boom": boom}).run_until_idle() == 3
    job = (await client.get(f"{J}/{jid}", headers=h)).json()
    assert calls == [1, 2, 3]
    assert job["status"] == "failed"
    assert job["attempts"] == 3 == job["max_attempts"]
    assert job["error"] == "RuntimeError: kaboom: bad input"
    assert job["result"] is None


async def test_retry_uses_exponential_backoff(client, app, signup, user_id_of, make_worker) -> None:  # type: ignore[no-untyped-def]
    assert [queue.backoff_seconds(n, 2.0) for n in (1, 2, 3)] == [2.0, 4.0, 8.0]
    h = await signup()

    async def boom(ctx: JobContext) -> dict[str, Any] | None:
        raise ValueError("nope")

    jid = await _enqueue(app, await user_id_of(h), "boom")
    worker = make_worker({"boom": boom}, job_backoff_base_seconds=60)
    assert await worker.run_until_idle() == 1  # the retry is scheduled ~60 s ahead
    row = await _row(app, jid)
    assert row["status"] == "queued" and row["attempts"] == 1 and row["error"] == "ValueError: nope"
    assert row["run_after"] > datetime.now(UTC) + timedelta(seconds=50)
    assert row["locked_by"] is None


async def test_unknown_kind_fails_without_retry(
    client, app, signup, user_id_of, make_worker
) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    jid = await _enqueue(app, await user_id_of(h), "mystery")
    assert await make_worker({}).run_until_idle() == 1
    job = (await client.get(f"{J}/{jid}", headers=h)).json()
    assert job["status"] == "failed" and job["attempts"] == 1
    assert "No handler registered" in job["error"]


async def test_stale_running_job_is_requeued(client, app, signup, user_id_of, make_worker) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    jid = await _enqueue(app, await user_id_of(h))
    async with app.state.sessionmaker() as session:
        claimed = await queue.claim(session, "dead-worker")
    assert claimed is not None and claimed.id == jid
    worker = make_worker({"noop": _ok})
    assert await worker.run_until_idle() == 0  # leased: nothing else to claim
    assert await worker.requeue_stale() == 0  # lease is fresh

    async with app.state.sessionmaker() as session:
        await session.execute(
            text("UPDATE jobs SET heartbeat_at = now() - interval '2 minutes' WHERE id = :i"),
            {"i": jid},
        )
        await session.commit()
    assert await worker.requeue_stale() == 1
    row = await _row(app, jid)
    assert row["status"] == "queued" and row["locked_by"] is None

    assert await worker.run_until_idle() == 1
    assert (await _row(app, jid))["status"] == "completed"


async def test_stale_job_out_of_attempts_fails(
    client, app, signup, user_id_of, make_worker
) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    jid = await _enqueue(app, await user_id_of(h), max_attempts=1)
    async with app.state.sessionmaker() as session:
        await queue.claim(session, "dead-worker")
        await session.execute(
            text("UPDATE jobs SET heartbeat_at = now() - interval '2 minutes' WHERE id = :i"),
            {"i": jid},
        )
        await session.commit()
    assert await make_worker({}).requeue_stale() == 0
    row = await _row(app, jid)
    assert row["status"] == "failed" and "heartbeat" in row["error"]


async def test_lost_lease_cannot_overwrite_state(client, app, signup, user_id_of) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    jid = await _enqueue(app, await user_id_of(h))
    async with app.state.sessionmaker() as session:
        await queue.claim(session, "w1")
        assert await queue.complete(session, jid, "someone-else", {"x": 1}) is False
        assert await queue.heartbeat(session, jid, "w1") is True
        assert await queue.set_progress(session, jid, "w1", 250, "over") is True
        assert (await _row(app, jid))["progress"] == 100  # clamped
        assert await queue.fail(session, jid, "someone-else", "e") is None


async def test_claim_skip_locked_gives_distinct_jobs(client, app, signup, user_id_of) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    owner = await user_id_of(h)
    a = await _enqueue(app, owner)
    b = await _enqueue(app, owner)

    async def take(name: str) -> uuid.UUID | None:
        async with app.state.sessionmaker() as session:
            job = await queue.claim(session, name)
            return job.id if job else None

    got = await asyncio.gather(take("w1"), take("w2"), take("w3"))
    assert {g for g in got if g} == {a, b}
    assert got.count(None) == 1


async def test_run_after_in_future_is_not_claimed(
    client, app, signup, user_id_of, make_worker
) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    await _enqueue(app, await user_id_of(h), run_after=datetime.now(UTC) + timedelta(hours=1))
    assert await make_worker({"noop": _ok}).run_until_idle() == 0


async def _ok(ctx: JobContext) -> dict[str, Any] | None:
    return {"ok": True}


async def test_cancel_queued_job(client, app, signup, user_id_of, make_worker) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    jid = await _enqueue(app, await user_id_of(h))
    res = await client.post(f"{J}/{jid}/cancel", headers=h)
    assert res.status_code == 200 and res.json()["status"] == "cancelled"
    assert (await client.post(f"{J}/{jid}/cancel", headers=h)).json()["status"] == "cancelled"
    assert await make_worker({"noop": _ok}).run_until_idle() == 0
    assert (await _row(app, jid))["status"] == "cancelled"


async def test_cancel_running_job_stops_handler(
    client, app, signup, user_id_of, make_worker
) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    started = asyncio.Event()
    units_done: list[int] = []

    async def long_job(ctx: JobContext) -> dict[str, Any] | None:
        for unit in range(200):
            await ctx.raise_if_cancelled()
            units_done.append(unit)
            started.set()
            await asyncio.sleep(0.05)
        return {"finished": True}

    jid = await _enqueue(app, await user_id_of(h), "long")
    runner = asyncio.create_task(make_worker({"long": long_job}).run_until_idle())
    await asyncio.wait_for(started.wait(), 10)
    assert (await client.get(f"{J}/{jid}", headers=h)).json()["status"] == "running"
    assert (await client.post(f"{J}/{jid}/cancel", headers=h)).json()["status"] == "cancelled"
    assert await asyncio.wait_for(runner, 10) == 1
    row = await _row(app, jid)
    assert row["status"] == "cancelled" and row["result"] is None
    assert len(units_done) < 200


async def test_cannot_cancel_finished_job(client, app, signup, user_id_of, make_worker) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    jid = await _enqueue(app, await user_id_of(h))
    await make_worker({"noop": _ok}).run_until_idle()
    res = await client.post(f"{J}/{jid}/cancel", headers=h)
    assert res.status_code == 400
    assert res.json()["error"]["details"] == {"status": "completed"}


async def test_other_users_job_is_404(client, app, signup, user_id_of) -> None:  # type: ignore[no-untyped-def]
    a = await signup("a@example.com")
    b = await signup("b@example.com")
    jid = await _enqueue(app, await user_id_of(a))
    for method, path in (
        ("GET", f"{J}/{jid}"),
        ("POST", f"{J}/{jid}/cancel"),
        ("GET", f"{J}/{jid}/events"),
    ):
        res = await client.request(method, path, headers=b)
        assert res.status_code == 404, (method, path)
        assert res.json()["error"]["code"] == "NOT_FOUND"
    assert (await client.get(f"{J}/{jid}", headers=a)).status_code == 200
    assert (await client.get(f"{J}/{uuid.uuid4()}", headers=a)).status_code == 404
    assert (await client.get(f"{J}/{jid}")).status_code == 401


async def test_list_jobs_filters_and_scopes(client, app, signup, user_id_of, make_worker) -> None:  # type: ignore[no-untyped-def]
    a = await signup("a@example.com")
    b = await signup("b@example.com")
    owner_a = await user_id_of(a)
    await _enqueue(app, owner_a, "noop")
    await _enqueue(app, owner_a, "noop")
    other = await _enqueue(app, owner_a, "other")
    await _enqueue(app, await user_id_of(b), "noop")
    await client.post(f"{J}/{other}/cancel", headers=a)
    await make_worker({"noop": _ok}).run_until_idle()

    page = (await client.get(J, headers=a)).json()
    assert page["total"] == 3 and page["page"] == 1 and page["per_page"] == 20
    assert {j["kind"] for j in page["items"]} == {"noop", "other"}
    assert (await client.get(J, params={"kind": "other"}, headers=a)).json()["total"] == 1
    assert (await client.get(J, params={"status": "cancelled"}, headers=a)).json()["total"] == 1
    done = (await client.get(J, params={"status": "completed", "per_page": 1}, headers=a)).json()
    assert done["total"] == 2 and len(done["items"]) == 1
    assert (await client.get(J, params={"status": "weird"}, headers=a)).status_code == 400
    assert (await client.get(J, params={"per_page": 101}, headers=a)).status_code == 422
    assert (await client.get(J)).status_code == 401


async def test_lifespan_runs_background_worker(client, app, signup, user_id_of) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    jid = await _enqueue(app, await user_id_of(h))
    assert app.state.settings.run_worker is True
    async with app.router.lifespan_context(app):
        for _ in range(100):  # bounded wait for the in-process worker (poll interval 1 s)
            if (await _row(app, jid))["status"] == "completed":
                break
            await asyncio.sleep(0.1)
    assert (await _row(app, jid))["status"] == "completed"
    assert app.state.worker._tasks == []


async def test_worker_cli_once(client, app, signup, user_id_of, database_url, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from typer.testing import CliRunner

    h = await signup()
    jid = await _enqueue(app, await user_id_of(h))
    monkeypatch.setenv("RETRIVEX_DATABASE_URL", database_url)
    get_settings.cache_clear()
    try:
        res = await asyncio.to_thread(lambda: CliRunner().invoke(cli_app, ["worker", "--once"]))
    finally:
        get_settings.cache_clear()
    assert res.exit_code == 0, res.output
    assert "ran 1 job(s)" in res.output
    assert (await _row(app, jid))["status"] == "completed"


async def test_an_owner_with_nothing_running_is_claimed_first(  # type: ignore[no-untyped-def]
    client, app, signup, user_id_of
) -> None:
    # covers: X-JOB-01. One user's queue must not keep another's job out of the free loop.
    busy = await user_id_of(await signup())
    idle = await user_id_of(await signup("b@example.com"))
    queued = [await _enqueue(app, busy) for _ in range(3)]
    other = await _enqueue(app, idle)

    async def take(name: str) -> uuid.UUID:
        async with app.state.sessionmaker() as session:
            job = await queue.claim(session, name)
        assert job is not None
        return job.id

    # Nobody runs anything: the oldest job. Then the owner who has nothing running goes first,
    # and when both have one, the oldest again.
    assert [await take(n) for n in "abc"] == [queued[0], other, queued[1]]
