"""Request body limits and pre-body authentication. covers: F-DOC-01, F-DOC-02"""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi import FastAPI

from retrivex.body_limit import MB, MULTIPART_OVERHEAD_BYTES, Upload, body_limit, upload_kind
from retrivex.config import Settings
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
