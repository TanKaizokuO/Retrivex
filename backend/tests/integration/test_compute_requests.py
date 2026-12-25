"""Requests that compute, on the running application: the wait for a turn is bounded, and nothing
is computed for a client that has gone (review B4, finding 3).

covers: F-ANL-01, F-ANL-05, X-BEN-01
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from retrivex import isolation
from retrivex.compute import INLINE_MAX_CHARS
from retrivex.config import Settings
from retrivex.main import create_app

V = "/api/v1"
LARGE = "A sentence about ports and harbours. " * (INLINE_MAX_CHARS // 30)


@pytest.fixture
def app(database_url: str, tmp_path: Path) -> FastAPI:
    return create_app(
        Settings(
            database_url=database_url,
            environment="test",
            upload_dir=str(tmp_path / "uploads"),
            compute_wait_seconds=0.5,
        )
    )


@pytest.fixture
async def taken(app: FastAPI) -> AsyncIterator[None]:
    """Both compute slots are in use."""
    size = app.state.settings.compute_max_concurrency
    held = [isolation.slot("compute", size) for _ in range(size)]
    for slot in held:
        await slot.__aenter__()
    yield
    for slot in held:
        await slot.__aexit__(None, None, None)


class Endless:
    """Stands in for `isolation.run_child`: a child that runs until it is cancelled."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.killed = asyncio.Event()

    async def run(self, *_: Any, **__: Any) -> tuple[int, bytes]:
        self.started.set()
        try:
            await asyncio.Event().wait()
        finally:
            self.killed.set()
        raise AssertionError("unreachable")


@pytest.fixture
def child(monkeypatch: pytest.MonkeyPatch) -> Endless:
    stub = Endless()
    monkeypatch.setattr(isolation, "run_child", stub.run)
    return stub


async def test_a_request_waits_a_bounded_time_for_a_slot(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    taken: None,
) -> None:
    headers = await signup()
    reply = await asyncio.wait_for(
        client.post(f"{V}/suggest/profile", json={"text": LARGE}, headers=headers), 10
    )
    assert reply.status_code == 429, reply.text
    assert reply.json()["error"]["details"] == {"reason": "busy"}
    assert int(reply.headers["retry-after"]) > 0


# -- a client that goes away ----------------------------------------------------------------------


class Caller:
    """Drives the application as a server does, so that the client can disconnect."""

    def __init__(self, app: FastAPI, path: str, request: httpx.Request) -> None:
        self.gone = asyncio.Event()
        self.status: int | None = None
        body = request.read()
        sent = False

        async def receive() -> dict[str, Any]:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            await self.gone.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                self.status = message["status"]

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(k.lower(), v) for k, v in request.headers.raw],
            "client": ("127.0.0.1", 1234),
            "server": ("test", 80),
        }
        self.task = asyncio.ensure_future(app(scope, receive, send))


ROUTES = ["profile", "recommend", "analyze", "corpus", "project"]


async def request_for(
    route: str, client: httpx.AsyncClient, headers: dict[str, str]
) -> tuple[str, httpx.Request]:
    files = {"file": ("a.txt", LARGE.encode())}
    if route == "project":
        made = await client.post(f"{V}/projects", json={"name": "p"}, headers=headers)
        path = f"{V}/projects/{uuid.UUID(made.json()['id'])}"
        stored = await client.post(f"{path}/documents", files=files, headers=headers)
        assert stored.status_code == 201, stored.text
        async with client.app.state.sessionmaker() as session:  # type: ignore[attr-defined]
            await mark_ready(session, stored.json()["id"])
        path = f"{path}/analyze"
        return path, client.build_request("POST", path, headers=headers)
    path = {
        "profile": f"{V}/suggest/profile",
        "recommend": f"{V}/suggest/recommend",
        "analyze": f"{V}/analyze",
        "corpus": f"{V}/analyze/corpus",
    }[route]
    if route == "analyze":
        return path, client.build_request("POST", path, files=files, headers=headers)
    if route == "corpus":
        return path, client.build_request(
            "POST", path, files=[("files", ("a.txt", LARGE.encode()))], headers=headers
        )
    body = {"text": LARGE}
    return path, client.build_request("POST", path, json=body, headers=headers)


async def mark_ready(session: Any, document_id: str) -> None:
    from sqlalchemy import update

    from retrivex.db.models.document import Document

    await session.execute(
        update(Document)
        .where(Document.id == uuid.UUID(document_id))
        .values(status="ready", is_processed=True, extracted_text=LARGE)
    )
    await session.commit()


@pytest.mark.parametrize("route", ROUTES)
async def test_the_child_is_killed_when_the_client_has_gone(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    app: FastAPI,
    child: Endless,
    route: str,
) -> None:
    headers = await signup()
    client.app = app  # type: ignore[attr-defined]
    path, request = await request_for(route, client, headers)
    caller = Caller(app, path, request)
    await asyncio.wait_for(child.started.wait(), 20)
    caller.gone.set()
    await asyncio.wait_for(child.killed.wait(), 5)
    await asyncio.wait_for(caller.task, 5)


async def test_waiting_stops_when_the_client_has_gone(
    database_url: str,
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    app: FastAPI,
    child: Endless,
    taken: None,
) -> None:
    headers = await signup()
    app.state.settings.compute_wait_seconds = 60
    path, request = await request_for("profile", client, headers)
    caller = Caller(app, path, request)
    await asyncio.sleep(0.5)
    assert not caller.task.done()
    caller.gone.set()
    await asyncio.wait_for(caller.task, 5)
    assert not child.started.is_set()
    app.state.settings.compute_wait_seconds = 0.5
