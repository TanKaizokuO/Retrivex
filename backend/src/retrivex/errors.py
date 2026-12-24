"""One error envelope: {"error": {"code", "message", "request_id", "details"}}."""

import re
from enum import StrEnum
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from retrivex.chunking.base import ChunkingError
from retrivex.clip import MAX_ERROR_MESSAGE_CHARS, MAX_LISTED_ERRORS, clipped
from retrivex.cost.pricing import UnknownModelError
from retrivex.logging import REQUEST_ID_HEADER, get_request_id
from retrivex.rerank.base import RerankerError
from retrivex.retrieval.base import RetrievalError

GENERIC_500_MESSAGE = "An unexpected error occurred"


class ErrorCode(StrEnum):
    """Error codes (spec B.5) and their HTTP status."""

    AUTHENTICATION_REQUIRED = "AUTHENTICATION_REQUIRED"
    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    TOKEN_EXPIRED = "TOKEN_EXPIRED"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    NOT_FOUND = "NOT_FOUND"
    ALREADY_EXISTS = "ALREADY_EXISTS"
    BAD_REQUEST = "BAD_REQUEST"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    PDF_EXTRACTION_ERROR = "PDF_EXTRACTION_ERROR"
    RATE_LIMIT_EXCEEDED = "RATE_LIMIT_EXCEEDED"
    EXTERNAL_SERVICE_ERROR = "EXTERNAL_SERVICE_ERROR"
    DATABASE_ERROR = "DATABASE_ERROR"
    INTERNAL_ERROR = "INTERNAL_ERROR"


STATUS_FOR_CODE: dict[ErrorCode, int] = {
    ErrorCode.AUTHENTICATION_REQUIRED: 401,
    ErrorCode.INVALID_CREDENTIALS: 401,
    ErrorCode.TOKEN_EXPIRED: 401,
    ErrorCode.PERMISSION_DENIED: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.ALREADY_EXISTS: 409,
    ErrorCode.BAD_REQUEST: 400,
    ErrorCode.VALIDATION_ERROR: 422,
    ErrorCode.PDF_EXTRACTION_ERROR: 422,
    ErrorCode.RATE_LIMIT_EXCEEDED: 429,
    ErrorCode.EXTERNAL_SERVICE_ERROR: 502,
    ErrorCode.DATABASE_ERROR: 503,
    ErrorCode.INTERNAL_ERROR: 500,
}

# Generic HTTP status -> code, for plain HTTPException raised by routes or the framework.
_CODE_FOR_STATUS: dict[int, ErrorCode] = {
    400: ErrorCode.BAD_REQUEST,
    401: ErrorCode.AUTHENTICATION_REQUIRED,
    403: ErrorCode.PERMISSION_DENIED,
    404: ErrorCode.NOT_FOUND,
    409: ErrorCode.ALREADY_EXISTS,
    422: ErrorCode.VALIDATION_ERROR,
    429: ErrorCode.RATE_LIMIT_EXCEEDED,
    502: ErrorCode.EXTERNAL_SERVICE_ERROR,
    503: ErrorCode.DATABASE_ERROR,
}


class AppError(Exception):
    """A domain error with a stable code; rendered through the envelope."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        status_code: int | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}
        self.status_code = status_code or STATUS_FOR_CODE[code]
        self.headers = headers


def is_spending_limit(exc: AppError) -> bool:
    """Whether a limit on paid calls refused the call: it stops the work and is never reported as
    one step's own failure."""
    return (
        exc.code is ErrorCode.RATE_LIMIT_EXCEEDED
        or exc.details.get("reason") == "request_too_large_for_limit"
    )


_LONE_SURROGATE = re.compile(r"[\ud800-\udfff]")


def _encodable(value: Any) -> Any:
    """`value` with every lone surrogate replaced. An error may quote what the request sent, and
    a response that cannot be encoded as UTF-8 would be a 500 instead of that error."""
    if isinstance(value, str):
        return _LONE_SURROGATE.sub("\ufffd", value)
    if isinstance(value, dict):
        return {_encodable(k): _encodable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_encodable(v) for v in value]
    return value


def error_response(
    status_code: int,
    code: ErrorCode,
    message: str,
    *,
    details: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Build the envelope response, stamping the current request id."""
    request_id = get_request_id()
    out_headers = dict(headers or {})
    if request_id:
        out_headers[REQUEST_ID_HEADER] = request_id
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": code.value,
                "message": _encodable(message),
                "request_id": request_id,
                "details": _encodable(details or {}),
            }
        },
        headers=out_headers,
    )


def unhandled_error_response(request: Request, exc: Exception) -> Response:
    """Generic 500. The exception itself is logged by the request middleware, never returned."""
    return error_response(500, ErrorCode.INTERNAL_ERROR, GENERIC_500_MESSAGE)


async def _handle_app_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, AppError)
    return error_response(
        exc.status_code, exc.code, exc.message, details=exc.details, headers=exc.headers
    )


async def _handle_chunking_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, ChunkingError)
    return error_response(400, ErrorCode.BAD_REQUEST, str(exc))


async def _handle_retrieval_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, RetrievalError)
    return error_response(
        400, ErrorCode.BAD_REQUEST, exc.message, details={"reason": exc.reason, **exc.details}
    )


async def _handle_unknown_model(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, UnknownModelError)
    return error_response(
        422,
        ErrorCode.VALIDATION_ERROR,
        str(exc),
        details={"kind": exc.kind, "model": exc.model, "known_models": exc.known},
    )


async def _handle_reranker_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, RerankerError)
    code = ErrorCode.EXTERNAL_SERVICE_ERROR if exc.status_code >= 500 else ErrorCode.BAD_REQUEST
    return error_response(
        exc.status_code, code, exc.message, details={"reason": exc.reason, **exc.details}
    )


async def _handle_http_exception(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, StarletteHTTPException)
    status = exc.status_code
    if status >= 500 and status not in _CODE_FOR_STATUS:
        code = ErrorCode.INTERNAL_ERROR
    else:
        code = _CODE_FOR_STATUS.get(status, ErrorCode.BAD_REQUEST)
    detail = exc.detail
    details: dict[str, Any] = {}
    if isinstance(detail, str):
        message = detail
    else:
        message = _phrase(status)
        details = {"detail": detail}
    headers = dict(exc.headers) if exc.headers else None
    return error_response(status, code, message, details=details, headers=headers)


async def _handle_validation_error(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, RequestValidationError)
    # Deliberately drop `input` and `ctx`: they can echo request content.
    # `loc` and `msg` can quote it too, and a body of unknown keys has one error per key: both the
    # list (`details.omitted` counts the rest) and each string in it are bounded.
    found = exc.errors()
    errors = [
        {
            "loc": [clipped(p) if isinstance(p, str) else p for p in err.get("loc", ())],
            "msg": clipped(err.get("msg", ""), MAX_ERROR_MESSAGE_CHARS),
            "type": err.get("type", ""),
        }
        for err in found[:MAX_LISTED_ERRORS]
    ]
    details: dict[str, Any] = {"errors": errors}
    if len(found) > MAX_LISTED_ERRORS:
        details["omitted"] = len(found) - MAX_LISTED_ERRORS
    return error_response(
        422, ErrorCode.VALIDATION_ERROR, "Request validation failed", details=details
    )


def _phrase(status: int) -> str:
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "Error"


def install_error_handlers(app: FastAPI) -> None:
    """Register every handler so all error paths share the envelope."""
    app.add_exception_handler(AppError, _handle_app_error)
    app.add_exception_handler(ChunkingError, _handle_chunking_error)
    app.add_exception_handler(RetrievalError, _handle_retrieval_error)
    app.add_exception_handler(RerankerError, _handle_reranker_error)
    app.add_exception_handler(UnknownModelError, _handle_unknown_model)
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)
    app.add_exception_handler(HTTPException, _handle_http_exception)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(Exception, lambda r, e: unhandled_error_response(r, e))
