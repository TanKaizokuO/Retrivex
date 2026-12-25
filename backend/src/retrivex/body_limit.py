"""Request body limits, body timeouts and pre-body checks, as a pure ASGI middleware.

The framework reads (and, for multipart, spools to disk) a whole body before it resolves any
dependency, so both checks have to happen here:

- every request body is capped: a small cap for ordinary routes, a larger one for upload routes.
  A `Content-Length` over the cap is refused at once, and the bytes really received are counted,
  so a missing or lying header changes nothing;
- a cost request holds a few numbers, so its cap is much smaller and over it is 422, like any
  other invalid estimate request (a large one only builds a large list of validation errors);
- an upload route without a valid session is refused before its body is read;
- so is an upload that stores documents when its user is at a storage limit;
- one more than the uploads a user may have in flight, stored or only analysed, is 429 (counted
  per server process);
- what a signed-in user sends is read and thrown away before such a refusal is answered, so that
  a client still sending gets the answer rather than a reset connection. An unsigned request is
  refused without reading;
- a body that pauses too long, or takes too long as a whole, is 408. Timing stops with the last
  byte: an event stream then waits in `receive()` for the disconnect as long as it likes.

Every route that declares a file or form body must be listed in `_UPLOAD_ROUTES` (a test checks
the OpenAPI schema against it); an unlisted one only gets the small cap.
"""

import re
import uuid
from collections.abc import Callable
from enum import Enum

import anyio
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from retrivex.auth.deps import authenticate
from retrivex.config import Settings
from retrivex.errors import AppError, ErrorCode, error_response
from retrivex.ingest.validation import UploadRejected
from retrivex.services import quota

MB = 1024 * 1024
MULTIPART_OVERHEAD_BYTES = MB  # boundaries, part headers and form fields around the files
DATASET_IMPORT_MAX_BYTES = 10 * MB
COST_MAX_BYTES = 64 * 1024  # 20 compare configs with the longest model names fit many times
_COST_PREFIX = "/api/v1/cost/"
RETRY_AFTER_SECONDS = 5


class Upload(Enum):
    SINGLE = "single"  # one file (a ZIP is one file)
    MANY = "many"  # several files in one request
    DATASET = "dataset"


_PROJECT = r"/api/v1/projects/[^/]+"
_UPLOAD_ROUTES: tuple[tuple[re.Pattern[str], Upload], ...] = tuple(
    (re.compile(pattern), kind)
    for pattern, kind in (
        (r"/api/v1/analyze", Upload.SINGLE),
        (r"/api/v1/analyze/corpus", Upload.MANY),
        (r"/api/v1/documents", Upload.SINGLE),
        (r"/api/v1/documents/zip", Upload.SINGLE),
        (r"/api/v1/documents/batch", Upload.MANY),
        (_PROJECT + r"/documents", Upload.SINGLE),
        (_PROJECT + r"/documents/zip", Upload.SINGLE),
        (_PROJECT + r"/documents/batch", Upload.MANY),
        (r"/api/v1/datasets/import", Upload.DATASET),
    )
)


def upload_kind(method: str, path: str) -> Upload | None:
    """What kind of upload route this is, or None for an ordinary route."""
    if method != "POST":
        return None
    path = path.removesuffix("\n")  # the router's `$` matches before one final newline
    return next((kind for pattern, kind in _UPLOAD_ROUTES if pattern.fullmatch(path)), None)


def takes_a_slot(method: str, path: str) -> bool:
    """Whether this upload is one of the user's few in flight: kept, or read and analysed."""
    return stores_documents(method, path) or (
        method == "POST" and _ANALYSIS_ROUTES.fullmatch(path.removesuffix("\n")) is not None
    )


_ANALYSIS_ROUTES = re.compile(r"/api/v1/analyze(/corpus)?")
_STORING_ROUTES = re.compile(rf"(/api/v1|{_PROJECT})/documents(/zip|/batch)?")


def stores_documents(method: str, path: str) -> bool:
    """Whether this upload is kept, and so counts against the user's storage."""
    return method == "POST" and _STORING_ROUTES.fullmatch(path.removesuffix("\n")) is not None


def body_limit(settings: Settings, kind: Upload | None) -> int:
    """The largest body, in bytes, accepted on a route of this kind."""
    if kind is None:
        return settings.max_json_body_mb * MB
    if kind is Upload.DATASET:
        return DATASET_IMPORT_MAX_BYTES + MULTIPART_OVERHEAD_BYTES
    size_mb = settings.max_upload_size_mb
    if kind is Upload.MANY:
        size_mb = max(size_mb, settings.zip_max_total_mb)
    return size_mb * MB + MULTIPART_OVERHEAD_BYTES


class _BodyRefusedError(Exception):
    pass


class BodyLimitMiddleware:
    """Must sit inside the CORS and request-logging middleware so refusals get their headers."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        settings: Settings = scope["app"].state.settings
        path = scope["path"].removeprefix(scope.get("root_path", ""))
        kind = upload_kind(scope["method"], path)
        limit = body_limit(settings, kind)
        too_large = _too_large
        if path.startswith(_COST_PREFIX):
            limit, too_large = min(limit, COST_MAX_BYTES), _invalid_size
        request = Request(scope)
        storing = kind is not None and stores_documents(scope["method"], path)
        user_id: uuid.UUID | None = None
        if kind is not None:
            try:
                async with scope["app"].state.sessionmaker() as session:
                    user_id = (await authenticate(request, session)).id
                    if storing:
                        await quota.require_room(session, settings, user_id)
            except AppError as exc:
                await _refuse_upload(scope, receive, send, exc, settings, signed_in=user_id)
                return
            except UploadRejected as exc:
                await _refuse_upload(
                    scope, receive, send, _rejected(exc), settings, signed_in=user_id
                )
                return
        declared = request.headers.get("content-length", "")
        if declared.isdecimal() and int(declared) > limit:
            await _refuse_upload(
                scope, receive, send, too_large(limit), settings, signed_in=user_id
            )
            return

        total = (
            settings.json_body_timeout_seconds
            if kind is None
            else settings.upload_body_timeout_seconds
        )
        guard = _Guard(receive, send, limit, too_large, settings.body_idle_timeout_seconds, total)
        if user_id is None or not takes_a_slot(scope["method"], path):
            await guard.serve(self.app, scope)
            return
        slots: dict[uuid.UUID, int] = scope["app"].state.upload_slots
        if slots.get(user_id, 0) >= settings.max_concurrent_uploads_per_user:
            await _refuse_upload(
                scope, receive, send, _too_many_uploads(), settings, signed_in=user_id
            )
            return
        slots[user_id] = slots.get(user_id, 0) + 1
        try:
            await guard.serve(self.app, scope)
        finally:  # also after an error, a disconnect and a cancellation
            slots[user_id] -= 1
            if not slots[user_id]:
                del slots[user_id]


class _Guard:
    """One request's body, counted and timed; `refusal` replaces whatever the app then answers."""

    def __init__(
        self,
        receive: Receive,
        send: Send,
        limit: int,
        too_large: Callable[[int], AppError],
        idle_seconds: float,
        total_seconds: float,
    ) -> None:
        self.receive = receive
        self.send = send
        self.limit = limit
        self.too_large = too_large
        self.idle_seconds = idle_seconds
        self.total_seconds = total_seconds
        self.received = 0
        self.deadline: float | None = None  # from the first read
        self.complete = False
        self.refusal: AppError | None = None
        self.started = False

    async def serve(self, app: ASGIApp, scope: Scope) -> None:
        try:
            await app(scope, self.limited_receive, self.guarded_send)
        except Exception:
            if self.refusal is None:
                raise
        if self.refusal is not None and not self.started:
            await _refuse(scope, self.receive, self.send, self.refusal)

    def _fail(self, refusal: AppError) -> _BodyRefusedError:
        self.refusal = refusal
        return _BodyRefusedError()

    async def limited_receive(self) -> Message:
        if self.complete:  # nothing left to time: this waits for the disconnect
            return await self.receive()
        now = anyio.current_time()
        if self.deadline is None:
            self.deadline = now + self.total_seconds
        try:
            with anyio.fail_after(min(self.idle_seconds, self.deadline - now)):
                message = await self.receive()
        except TimeoutError:
            raise self._fail(_timed_out()) from None
        if message["type"] != "http.request":
            self.complete = True
            return message
        self.received += len(message.get("body", b""))
        if self.received > self.limit:
            raise self._fail(self.too_large(self.limit))
        self.complete = not message.get("more_body", False)
        return message

    async def guarded_send(self, message: Message) -> None:
        # After a refusal the framework answers with its own "cannot parse the body" error.
        if self.refusal is not None:
            return
        self.started = self.started or message["type"] == "http.response.start"
        await self.send(message)


def _too_large(limit: int) -> AppError:
    return AppError(
        ErrorCode.BAD_REQUEST,
        f"The request body exceeds the limit of {limit / MB:g} MB",
        status_code=413,
        details={"reason": "request_too_large"},
    )


def _timed_out() -> AppError:
    return AppError(
        ErrorCode.BAD_REQUEST,
        "The request body took too long to arrive",
        status_code=408,
        details={"reason": "request_timeout"},
    )


def _too_many_uploads() -> AppError:
    return AppError(
        ErrorCode.RATE_LIMIT_EXCEEDED,
        "Too many uploads at once; wait for one to finish",
        details={"reason": "too_many_uploads"},
        headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
    )


def _rejected(exc: UploadRejected) -> AppError:
    return AppError(
        ErrorCode.BAD_REQUEST,
        exc.message,
        status_code=exc.status_code,
        details={"reason": exc.reason},
    )


def _invalid_size(limit: int) -> AppError:
    return AppError(
        ErrorCode.VALIDATION_ERROR,
        f"The request body exceeds the limit of {limit // 1024} KB",
        details={"reason": "request_too_large"},
    )


async def _refuse_upload(
    scope: Scope,
    receive: Receive,
    send: Send,
    error: AppError,
    settings: Settings,
    *,
    signed_in: uuid.UUID | None,
) -> None:
    """`_refuse`, after reading a signed-in user's body. It holds no upload slot and no database
    connection meanwhile, and it is bounded: by the largest upload any route takes, and by the
    times an accepted upload has."""
    if signed_in is not None:
        await _discard(
            scope,
            receive,
            body_limit(settings, Upload.MANY),
            settings.body_idle_timeout_seconds,
            settings.upload_body_timeout_seconds,
        )
    await _refuse(scope, receive, send, error)


async def _discard(
    scope: Scope, receive: Receive, limit: int, idle_seconds: float, total_seconds: float
) -> None:
    """Read the body and keep nothing of it. One that says it is longer than `limit` is left."""
    declared = Request(scope).headers.get("content-length", "")
    if declared.isdecimal() and int(declared) > limit:
        return
    received = 0
    with anyio.move_on_after(total_seconds):
        while received <= limit:
            message: Message | None = None
            with anyio.move_on_after(idle_seconds):
                message = await receive()
            if message is None or message["type"] != "http.request":
                return
            received += len(message.get("body", b""))
            if not message.get("more_body", False):
                return


async def _refuse(scope: Scope, receive: Receive, send: Send, error: AppError) -> None:
    """Answer in the error envelope and close the connection: the rest of the body is unwanted."""
    response = error_response(
        error.status_code,
        error.code,
        error.message,
        details=error.details,
        headers={**(error.headers or {}), "Connection": "close"},
    )
    await response(scope, receive, send)
