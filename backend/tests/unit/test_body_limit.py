"""Request body limits, body timeouts, upload slots and pre-body authentication.
covers: F-DOC-01, F-DOC-02"""

import asyncio
import json
import re
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI

from retrivex import body_limit as body_limit_module
from retrivex.body_limit import (
    MB,
    MULTIPART_OVERHEAD_BYTES,
    BodyLimitMiddleware,
    Upload,
    body_limit,
    stores_documents,
    upload_kind,
)
from retrivex.config import Settings
from retrivex.ingest.validation import UploadRejected
from retrivex.main import create_app

UPLOAD_PATHS = (
    "/api/v1/analyze",
    "/api/v1/analyze/corpus",
    "/api/v1/documents",
    "/api/v1/documents/zip",
    "/api/v1/documents/batch",
    "/api/v1/projects/00000000-0000-4000-8000-000000000000/documents",
    "/api/v1/projects/00000000-0000-4000-8000-000000000000/documents/zip",
    "/api/v1/projects/00000000-0000-4000-8000-000000000000/documents/batch",
    "/api/v1/datasets/import",
)


@dataclass
class Reply:
    status: int
    headers: dict[str, str]
    error: dict[str, Any]
    reads: int  # times the application asked for more of the body


@pytest.fixture(scope="module")
def app() -> FastAPI:
    return create_app(Settings(environment="test", max_json_body_mb=1))


async def post(
    app: FastAPI, path: str, chunks: Iterable[bytes], headers: dict[str, str] | None = None
) -> Reply:
    pieces = list(chunks)
    reads = 0
    sent: list[dict[str, Any]] = []
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "client": ("127.0.0.1", 1),
        "server": ("test", 80),
    }

    async def receive() -> dict[str, Any]:
        nonlocal reads
        reads += 1
        if not pieces:
            return {"type": "http.disconnect"}
        body = pieces.pop(0)
        return {"type": "http.request", "body": body, "more_body": bool(pieces)}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return Reply(
        status=start["status"],
        headers={k.decode(): v.decode() for k, v in start["headers"]},
        error=json.loads(body)["error"],
        reads=reads,
    )


# The router's `$` also matches before one final newline (`%0A`), so those are upload paths too.
@pytest.mark.parametrize("path", [*UPLOAD_PATHS, *(f"{p}\n" for p in UPLOAD_PATHS)])
@pytest.mark.parametrize("authorization", [None, "Bearer not-a-token"])
async def test_upload_without_a_session_is_refused_before_the_body_is_read(
    app: FastAPI, path: str, authorization: str | None
) -> None:
    headers = {"content-type": "multipart/form-data; boundary=x"}
    if authorization:
        headers["authorization"] = authorization
    reply = await post(app, path, [b"x" * 1024] * 4, headers)
    assert reply.status == 401
    assert reply.error["code"] == "AUTHENTICATION_REQUIRED"
    assert reply.reads == 0
    assert reply.headers["connection"] == "close"


async def test_declared_length_over_the_cap_is_refused_without_reading(app: FastAPI) -> None:
    headers = {"content-type": "application/json", "content-length": str(MB + 1)}
    reply = await post(app, "/api/v1/auth/login", [b"{"], headers)
    assert reply.status == 413
    assert reply.error["details"] == {"reason": "request_too_large"}
    assert reply.error["request_id"]
    assert reply.reads == 0


@pytest.mark.parametrize("declared", [None, "10"])
async def test_received_bytes_are_counted_whatever_the_header_says(
    app: FastAPI, declared: str | None
) -> None:
    headers = {"content-type": "application/json"}
    if declared:
        headers["content-length"] = declared
    piece = b" " * (256 * 1024)
    reply = await post(app, "/api/v1/auth/login", [piece] * 40, headers)
    assert reply.status == 413
    assert reply.error["code"] == "BAD_REQUEST"
    assert reply.error["details"] == {"reason": "request_too_large"}
    assert reply.reads == 5  # stopped at the first piece past the 1 MB cap


def test_every_route_with_a_file_or_form_body_is_an_upload_route(app: FastAPI) -> None:
    found = []
    for path, operations in app.openapi()["paths"].items():
        for method, operation in operations.items():
            content = operation.get("requestBody", {}).get("content", {})
            if any("form" in media for media in content):
                concrete = re.sub(r"\{[^}]+\}", "abc", path)
                assert upload_kind(method.upper(), concrete) is not None, (method, path)
                found.append(path)
    assert len(found) == len(UPLOAD_PATHS)
    assert upload_kind("GET", "/api/v1/documents") is None


def test_limits_follow_the_upload_settings() -> None:
    settings = Settings(max_upload_size_mb=3, zip_max_total_mb=7, max_json_body_mb=2)
    assert body_limit(settings, None) == 2 * MB
    assert body_limit(settings, Upload.SINGLE) == 3 * MB + MULTIPART_OVERHEAD_BYTES
    assert body_limit(settings, Upload.MANY) == 7 * MB + MULTIPART_OVERHEAD_BYTES
    assert body_limit(settings, Upload.DATASET) == 10 * MB + MULTIPART_OVERHEAD_BYTES


@pytest.mark.parametrize("route", ["compare", "estimate-ingestion", "estimate-query"])
@pytest.mark.parametrize("declared", [True, False])
async def test_cost_requests_have_a_small_cap(app: FastAPI, route: str, declared: bool) -> None:
    """A cost request holds a few numbers; a large one only makes a large error list (A3-1)."""
    body = b"x" * (65 * 1024)
    headers = {"content-type": "application/json"}
    if declared:
        headers["content-length"] = str(len(body))
    reply = await post(app, f"/api/v1/cost/{route}", [body], headers)
    assert reply.status == 422
    assert reply.error["code"] == "VALIDATION_ERROR"
    assert reply.error["details"] == {"reason": "request_too_large"}


# ---------------------------------------------------------------- timeouts and upload slots

Messages = list[dict[str, Any]]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Inner = Callable[[Any, Receive, Any], Awaitable[None]]

DOCUMENTS = "/api/v1/documents"


class Stubbed:
    """The middleware alone, in front of a stub application, with a signed-in user."""

    def __init__(self, inner: Inner, **overrides: Any) -> None:
        self.settings = Settings(environment="test", **overrides)
        self.slots: dict[uuid.UUID, int] = {}
        self.app = BodyLimitMiddleware(inner)
        state = SimpleNamespace(
            settings=self.settings, sessionmaker=_no_session, upload_slots=self.slots
        )
        self.owner = SimpleNamespace(state=state)

    async def call(self, path: str, receive: Receive, method: str = "POST") -> Messages:
        sent: Messages = []

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        scope = {
            "type": "http",
            "app": self.owner,
            "method": method,
            "path": path,
            "root_path": "",
            "query_string": b"",
            "headers": [],
        }
        await self.app(scope, receive, send)
        return sent


class _NoSession:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_: object) -> None:
        return None


def _no_session() -> _NoSession:
    return _NoSession()


@pytest.fixture
def signed_in(monkeypatch: pytest.MonkeyPatch) -> uuid.UUID:
    user = SimpleNamespace(id=uuid.uuid4())

    async def authenticate(*_: object) -> SimpleNamespace:
        return user

    async def require_room(*_: object) -> None:
        return None

    monkeypatch.setattr(body_limit_module, "authenticate", authenticate)
    monkeypatch.setattr(body_limit_module.quota, "require_room", require_room)
    return user.id


def body_of(*chunks: bytes, pause: float = 0, then_stall: bool = False) -> Receive:
    pieces = list(chunks)

    async def receive() -> dict[str, Any]:
        await asyncio.sleep(pause)
        if not pieces:
            if then_stall:
                await asyncio.sleep(3600)
            return {"type": "http.disconnect"}
        body = pieces.pop(0)
        return {"type": "http.request", "body": body, "more_body": bool(pieces) or then_stall}

    return receive


async def answer(send: Any, status: int = 200) -> None:
    await send({"type": "http.response.start", "status": status, "headers": []})
    await send({"type": "http.response.body", "body": b"{}"})


async def read_all(scope: Any, receive: Receive, send: Any) -> None:
    while (await receive()).get("more_body"):
        pass
    await answer(send)


def status_of(sent: Messages) -> int:
    return int(next(m for m in sent if m["type"] == "http.response.start")["status"])


def error_of(sent: Messages) -> dict[str, Any]:
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return dict(json.loads(body)["error"])


def headers_of(sent: Messages) -> dict[str, str]:
    start = next(m for m in sent if m["type"] == "http.response.start")
    return {k.decode(): v.decode() for k, v in start["headers"]}


@pytest.mark.parametrize(
    ("path", "stored"),
    [(p, "/documents" in p) for p in UPLOAD_PATHS] + [("/api/v1/projects", False)],
)
def test_the_routes_that_keep_an_upload(path: str, stored: bool) -> None:
    assert stores_documents("POST", path) is stored
    assert stores_documents("POST", path + "\n") is stored
    assert stores_documents("GET", path) is False


async def test_an_idle_body_is_408(signed_in: uuid.UUID) -> None:
    api = Stubbed(read_all, body_idle_timeout_seconds=0.05)
    for path in (DOCUMENTS, "/api/v1/auth/login"):
        sent = await api.call(path, body_of(b"x", then_stall=True))
        assert status_of(sent) == 408
        assert error_of(sent)["code"] == "BAD_REQUEST"
        assert error_of(sent)["details"] == {"reason": "request_timeout"}
        assert headers_of(sent)["connection"] == "close"
    assert api.slots == {}


@pytest.mark.parametrize(
    ("path", "setting"),
    [
        ("/api/v1/auth/login", "json_body_timeout_seconds"),
        (DOCUMENTS, "upload_body_timeout_seconds"),
    ],
)
async def test_a_dripping_body_is_408_at_its_total_time(
    signed_in: uuid.UUID, path: str, setting: str
) -> None:
    api = Stubbed(read_all, body_idle_timeout_seconds=5, **{setting: 0.15})
    started = asyncio.get_running_loop().time()
    sent = await api.call(path, body_of(*[b"x"] * 100, pause=0.02))
    assert status_of(sent) == 408
    assert asyncio.get_running_loop().time() - started < 1


async def test_an_upload_that_keeps_sending_outlives_the_idle_timeout(
    signed_in: uuid.UUID,
) -> None:
    api = Stubbed(read_all, body_idle_timeout_seconds=0.1, upload_body_timeout_seconds=30)
    sent = await api.call(DOCUMENTS, body_of(*[b"x"] * 10, pause=0.03))  # 0.3 s in all
    assert status_of(sent) == 200


async def test_a_stream_outlives_the_body_timeouts() -> None:
    async def events(scope: Any, receive: Receive, send: Any) -> None:
        await receive()  # the empty body
        await send({"type": "http.response.start", "status": 200, "headers": []})
        assert (await receive())["type"] == "http.disconnect"  # waits past every timeout
        await send({"type": "http.response.body", "body": b"{}"})

    api = Stubbed(events, body_idle_timeout_seconds=0.02, json_body_timeout_seconds=0.02)
    pieces = [{"type": "http.request", "body": b"", "more_body": False}]

    async def receive() -> dict[str, Any]:
        if pieces:
            return pieces.pop()
        await asyncio.sleep(0.1)
        return {"type": "http.disconnect"}

    sent = await api.call("/api/v1/jobs/1/events", receive, method="GET")
    assert status_of(sent) == 200
    assert sent[-1]["body"] == b"{}"


async def test_a_stalled_body_is_408_through_the_framework(app: FastAPI) -> None:
    """FastAPI turns a failed read into its own 400; that answer must not reach the client."""
    quick = create_app(Settings(environment="test", body_idle_timeout_seconds=0.05))
    sent: Messages = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/v1/auth/login",
        "raw_path": b"/api/v1/auth/login",
        "root_path": "",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json")],
        "client": ("127.0.0.1", 1),
        "server": ("test", 80),
    }
    await quick(scope, body_of(b'{"email":', then_stall=True), send)
    assert status_of(sent) == 408
    assert error_of(sent)["details"] == {"reason": "request_timeout"}
    assert error_of(sent)["request_id"]


async def test_a_third_upload_at_once_is_429_until_one_ends(signed_in: uuid.UUID) -> None:
    release = asyncio.Event()
    entered: asyncio.Queue[None] = asyncio.Queue()

    async def slow(scope: Any, receive: Receive, send: Any) -> None:
        entered.put_nowait(None)
        await release.wait()
        await answer(send)

    api = Stubbed(slow, max_concurrent_uploads_per_user=2)
    first = [asyncio.create_task(api.call(DOCUMENTS, body_of(b"x"))) for _ in range(2)]
    await entered.get()
    await entered.get()
    assert api.slots == {signed_in: 2}

    sent = await api.call(DOCUMENTS + "/batch", body_of(b"x"))
    assert status_of(sent) == 429
    assert error_of(sent)["code"] == "RATE_LIMIT_EXCEEDED"
    assert error_of(sent)["details"] == {"reason": "too_many_uploads"}
    assert headers_of(sent)["retry-after"] == "5"

    release.set()
    assert [status_of(s) for s in await asyncio.gather(*first)] == [200, 200]
    assert api.slots == {}
    assert status_of(await api.call(DOCUMENTS, body_of(b"x"))) == 200


async def test_upload_slots_are_released_after_an_error_a_disconnect_and_a_cancel(
    signed_in: uuid.UUID,
) -> None:
    async def failing(scope: Any, receive: Receive, send: Any) -> None:
        raise RuntimeError("boom")

    api = Stubbed(failing)
    with pytest.raises(RuntimeError):
        await api.call(DOCUMENTS, body_of(b"x"))
    assert api.slots == {}

    async def gone(scope: Any, receive: Receive, send: Any) -> None:
        assert (await receive())["type"] == "http.disconnect"
        raise ConnectionError

    api = Stubbed(gone)
    with pytest.raises(ConnectionError):
        await api.call(DOCUMENTS, body_of())
    assert api.slots == {}

    running = asyncio.Event()

    async def forever(scope: Any, receive: Receive, send: Any) -> None:
        running.set()
        await asyncio.sleep(3600)

    api = Stubbed(forever)
    task = asyncio.create_task(api.call(DOCUMENTS, body_of(b"x")))
    await running.wait()
    assert api.slots == {signed_in: 1}
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert api.slots == {}


async def test_uploads_that_are_not_kept_take_no_slot(signed_in: uuid.UUID) -> None:
    api = Stubbed(read_all, max_concurrent_uploads_per_user=1)
    api.slots[signed_in] = 1
    assert status_of(await api.call("/api/v1/datasets/import", body_of(b"x"))) == 200
    assert status_of(await api.call(DOCUMENTS, body_of(b"x"))) == 429


@pytest.mark.parametrize("path", ["/api/v1/analyze", "/api/v1/analyze/corpus"])
async def test_an_analysis_upload_takes_a_slot(signed_in: uuid.UUID, path: str) -> None:
    """Its extraction and analysis are as expensive as a stored upload's."""
    api = Stubbed(read_all, max_concurrent_uploads_per_user=1)
    api.slots[signed_in] = 1
    sent = await api.call(path, body_of(b"x"))
    assert status_of(sent) == 429
    assert error_of(sent)["details"] == {"reason": "too_many_uploads"}


def test_a_slow_upload_has_as_long_as_the_web_server_gives_it() -> None:
    # `frontend/server-preload.mjs` allows a request 3600 s; a slow upload within the size
    # limits needs more than the 600 s it used to get.
    assert Settings(environment="test").upload_body_timeout_seconds == 3600


def counted(receive: Receive) -> tuple[Receive, list[int]]:
    """`receive`, with the number of bytes it has handed out."""
    total = [0]

    async def counting() -> dict[str, Any]:
        message = await receive()
        total[0] += len(message.get("body", b""))
        return dict(message)

    return counting, total


@pytest.mark.parametrize("refusal", ["too_many_uploads", "quota_exceeded"])
async def test_a_refused_upload_of_a_signed_in_user_is_read_before_the_answer(
    signed_in: uuid.UUID, monkeypatch: pytest.MonkeyPatch, refusal: str
) -> None:
    """A client that is still sending when the connection closes never sees the answer."""
    api = Stubbed(read_all, max_concurrent_uploads_per_user=1)
    if refusal == "too_many_uploads":
        api.slots[signed_in] = 1
    else:

        async def full(*_: object) -> None:
            raise UploadRejected(413, "quota_exceeded", "No room")

        monkeypatch.setattr(body_limit_module.quota, "require_room", full)
    receive, read = counted(body_of(*[b"x" * 1000] * 20))
    read_at_answer: list[int] = []
    sent: Messages = []

    async def send(message: dict[str, Any]) -> None:
        read_at_answer.append(read[0])
        sent.append(message)

    scope = {
        "type": "http",
        "app": api.owner,
        "method": "POST",
        "path": DOCUMENTS,
        "root_path": "",
        "query_string": b"",
        "headers": [],
    }
    await api.app(scope, receive, send)
    assert error_of(sent)["details"] == {"reason": refusal}
    assert read_at_answer[0] == 20_000
    assert headers_of(sent)["connection"] == "close"


@pytest.mark.parametrize(
    "stalling", [{"body_idle_timeout_seconds": 0.1}, {"upload_body_timeout_seconds": 0.1}]
)
async def test_the_reading_of_a_refused_body_is_timed(
    signed_in: uuid.UUID, stalling: dict[str, float]
) -> None:
    api = Stubbed(read_all, max_concurrent_uploads_per_user=1, **stalling)
    api.slots[signed_in] = 1
    sent = await asyncio.wait_for(api.call(DOCUMENTS, body_of(b"x", then_stall=True)), 5)
    assert status_of(sent) == 429


async def test_the_reading_of_a_refused_body_is_bounded_by_size(signed_in: uuid.UUID) -> None:
    api = Stubbed(
        read_all, max_concurrent_uploads_per_user=1, max_upload_size_mb=1, zip_max_total_mb=1
    )
    api.slots[signed_in] = 1
    receive, read = counted(body_of(*[b"x" * MB] * 10))
    sent = await api.call(DOCUMENTS, receive)
    assert status_of(sent) == 429
    assert read[0] == 3 * MB  # just past the 2 MB an upload may be
