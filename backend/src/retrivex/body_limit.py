"""Request body limits and pre-body authentication, as a pure ASGI middleware.

The framework reads (and, for multipart, spools to disk) a whole body before it resolves any
dependency, so both checks have to happen here:

- every request body is capped: a small cap for ordinary routes, a larger one for upload routes.
  A `Content-Length` over the cap is refused at once, and the bytes really received are counted,
  so a missing or lying header changes nothing;
- a cost request holds a few numbers, so its cap is much smaller and over it is 422, like any
  other invalid estimate request (a large one only builds a large list of validation errors);
- an upload route without a valid session is refused before its body is read.

Every route that declares a file or form body must be listed in `_UPLOAD_ROUTES` (a test checks
the OpenAPI schema against it); an unlisted one only gets the small cap.
"""

import re
from enum import Enum

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from retrivex.auth.deps import authenticate
from retrivex.config import Settings
from retrivex.errors import AppError, ErrorCode, error_response

MB = 1024 * 1024
MULTIPART_OVERHEAD_BYTES = MB  # boundaries, part headers and form fields around the files
DATASET_IMPORT_MAX_BYTES = 10 * MB
COST_MAX_BYTES = 64 * 1024  # 20 compare configs with the longest model names fit many times
_COST_PREFIX = "/api/v1/cost/"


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


class _BodyTooLargeError(Exception):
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
        if kind is not None:
            try:
                async with scope["app"].state.sessionmaker() as session:
                    await authenticate(request, session)
            except AppError as exc:
                await _refuse(scope, receive, send, exc)
                return
        declared = request.headers.get("content-length", "")
        if declared.isdecimal() and int(declared) > limit:
            await _refuse(scope, receive, send, too_large(limit))
            return

        received = 0
        exceeded = False
        started = False

        async def limited_receive() -> Message:
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    exceeded = True
                    raise _BodyTooLargeError
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal started
            # Past the limit the framework answers with its own "cannot parse the body" error.
            if exceeded:
                return
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, limited_receive, guarded_send)
        except Exception:
            if not exceeded:
                raise
        if exceeded and not started:
            await _refuse(scope, receive, send, too_large(limit))


def _too_large(limit: int) -> AppError:
    return AppError(
        ErrorCode.BAD_REQUEST,
        f"The request body exceeds the limit of {limit / MB:g} MB",
        status_code=413,
        details={"reason": "request_too_large"},
    )


def _invalid_size(limit: int) -> AppError:
    return AppError(
        ErrorCode.VALIDATION_ERROR,
        f"The request body exceeds the limit of {limit // 1024} KB",
        details={"reason": "request_too_large"},
    )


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
