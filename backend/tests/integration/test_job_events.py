"""SSE progress channel. covers: F-PRJ-13, X-JOB-01"""

import asyncio
import json
import uuid
from typing import Any

from retrivex.jobs import queue
from retrivex.jobs.worker import JobContext

J = "/api/v1/jobs"


def parse_sse(body: str) -> list[tuple[str, dict[str, Any]]]:
    events = []
    for block in body.strip().split("\n\n"):
        lines = [ln for ln in block.splitlines() if not ln.startswith(":")]
        if not lines:
            continue
        name = next(ln[7:] for ln in lines if ln.startswith("event: "))
        data = next(ln[6:] for ln in lines if ln.startswith("data: "))
        events.append((name, json.loads(data)))
    return events


async def _enqueue(app, owner: str, kind: str) -> uuid.UUID:  # type: ignore[no-untyped-def]
    async with app.state.sessionmaker() as session:
        return (await queue.enqueue(session, owner_id=uuid.UUID(owner), kind=kind)).id


async def test_sse_progress_then_completed(client, app, signup, user_id_of, make_worker) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    started = asyncio.Event()

    async def staged(ctx: JobContext) -> dict[str, Any] | None:
        await ctx.set_progress(25, "stage one")
        started.set()
        await asyncio.sleep(0.8)  # longer than the 0.5 s event poll
        await ctx.set_progress(75, "stage two")
        await asyncio.sleep(0.8)
        return {"chunks": 3}

    jid = await _enqueue(app, await user_id_of(h), "staged")
    runner = asyncio.create_task(make_worker({"staged": staged}).run_until_idle())
    await asyncio.wait_for(started.wait(), 10)

    res = await client.get(f"{J}/{jid}/events", headers=h)  # subscribes after the job started
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/event-stream")
    assert await asyncio.wait_for(runner, 10) == 1

    events = parse_sse(res.text)
    names = [n for n, _ in events]
    assert names.count("progress") >= 1
    assert names[-1] == "completed" and names.count("completed") == 1
    assert all(n == "progress" for n in names[:-1])
    progress = [d["progress"] for n, d in events if n == "progress"]
    assert progress == sorted(progress)
    assert any(d["message"] == "stage two" for n, d in events if n == "progress")
    final = events[-1][1]
    assert final["status"] == "completed" and final["progress"] == 100
    assert final["result"] == {"chunks": 3} and final["job_id"] == str(jid)


async def test_sse_failed_event_carries_error(client, app, signup, user_id_of, make_worker) -> None:  # type: ignore[no-untyped-def]
    h = await signup()

    async def boom(ctx: JobContext) -> dict[str, Any] | None:
        raise RuntimeError("bad file")

    jid = await _enqueue(app, await user_id_of(h), "boom")
    await make_worker({"boom": boom}).run_until_idle()
    events = parse_sse((await client.get(f"{J}/{jid}/events", headers=h)).text)
    assert [n for n, _ in events] == ["failed"]
    assert events[0][1]["error"] == "RuntimeError: bad file"


async def test_sse_cancelled_terminal_event(client, app, signup, user_id_of) -> None:  # type: ignore[no-untyped-def]
    h = await signup()
    jid = await _enqueue(app, await user_id_of(h), "noop")

    async def cancel_soon() -> None:
        await asyncio.sleep(0.7)
        await client.post(f"{J}/{jid}/cancel", headers=h)

    canceller = asyncio.create_task(cancel_soon())
    res = await asyncio.wait_for(client.get(f"{J}/{jid}/events", headers=h), 10)
    await canceller
    events = parse_sse(res.text)
    assert events[0][0] == "progress" and events[0][1]["status"] == "queued"
    assert events[-1][0] == "cancelled"


async def test_sse_requires_auth_and_ownership(client, app, signup, user_id_of) -> None:  # type: ignore[no-untyped-def]
    a = await signup("a@example.com")
    b = await signup("b@example.com")
    jid = await _enqueue(app, await user_id_of(a), "noop")
    assert (await client.get(f"{J}/{jid}/events")).status_code == 401
    other = await client.get(f"{J}/{jid}/events", headers=b)
    assert other.status_code == 404 and other.headers["content-type"].startswith("application/json")
