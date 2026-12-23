"""JSON-lines logging and request-id plumbing. Never log document text, prompts or answers."""

import json
import logging
import re
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from retrivex.safe_errors import ScrubDatabaseErrors

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID_OK = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_request_id: ContextVar[str | None] = ContextVar("request_id", default=None)

# Extra attributes that may appear on a record and are copied into the JSON line.
_EXTRA_FIELDS = ("request_id", "method", "path", "status", "duration_ms", "error_type")

access_logger = logging.getLogger("retrivex.access")
error_logger = logging.getLogger("retrivex.error")
_SCRUB = ScrubDatabaseErrors()


def get_request_id() -> str | None:
    """Request id of the request being handled, if any."""
    return _request_id.get()


def new_request_id() -> str:
    """An 8-character request id."""
    return uuid.uuid4().hex[:8]


class JsonFormatter(logging.Formatter):
    """One JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        request_id = getattr(record, "request_id", None) or get_request_id()
        if request_id:
            payload["request_id"] = request_id
        for key in _EXTRA_FIELDS:
            if key != "request_id" and hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        elif record.exc_text:  # a scrubbed database error
            payload["exc"] = record.exc_text
        return json.dumps(payload, default=str)


def configure_logging(debug: bool = False) -> None:
    """Install the JSON handler on the root logger (idempotent)."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_retrivex", False):
            root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler._retrivex = True  # type: ignore[attr-defined]
    handler.addFilter(_SCRUB)
    root.addHandler(handler)
    # uvicorn logs escaped exceptions through its own handlers (adding twice is a no-op).
    logging.getLogger("uvicorn.error").addFilter(_SCRUB)
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("uvicorn.access").disabled = True


UnhandledHandler = Callable[[Request, Exception], Response]


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """Assign a request id, log one line per request, turn unhandled errors into a 500 envelope."""

    def __init__(self, app: Any, on_unhandled: UnhandledHandler) -> None:
        super().__init__(app)
        self._on_unhandled = on_unhandled

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        incoming = request.headers.get(REQUEST_ID_HEADER, "")
        request_id = incoming if _REQUEST_ID_OK.match(incoming) else new_request_id()
        token = _request_id.set(request_id)
        request.state.request_id = request_id
        started = time.perf_counter()
        try:
            try:
                response = await call_next(request)
            except Exception as exc:
                error_logger.error(
                    "unhandled error",
                    exc_info=(type(exc), exc, exc.__traceback__),
                    extra={"error_type": type(exc).__name__},
                )
                response = self._on_unhandled(request, exc)
            response.headers[REQUEST_ID_HEADER] = request_id
            duration_ms = round((time.perf_counter() - started) * 1000, 2)
            level = logging.WARNING if response.status_code >= 400 else logging.INFO
            access_logger.log(
                level,
                "request completed",
                extra={
                    "request_id": request_id,
                    "method": request.method,
                    "path": request.url.path,
                    "status": response.status_code,
                    "duration_ms": duration_ms,
                },
            )
            return response
        finally:
            _request_id.reset(token)
