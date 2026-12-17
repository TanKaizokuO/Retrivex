"""Error envelope, request ids and request logging. covers: F-PRJ-11"""

import json
import logging

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict

from retrivex.errors import AppError, ErrorCode
from retrivex.main import create_app


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    size: int


def build_app() -> FastAPI:
    app = create_app()

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("secret document text that must not leak")

    @app.get("/missing")
    async def missing() -> None:
        raise HTTPException(status_code=404, detail="Project not found")

    @app.get("/domain")
    async def domain() -> None:
        raise AppError(ErrorCode.ALREADY_EXISTS, "Name taken", details={"field": "name"})

    @app.get("/limited")
    async def limited() -> None:
        raise AppError(ErrorCode.RATE_LIMIT_EXCEEDED, "Slow down", headers={"Retry-After": "7"})

    @app.post("/items")
    async def items(item: Item) -> Item:
        return item

    return app


@pytest.fixture
async def client() -> httpx.AsyncClient:  # type: ignore[misc]
    transport = httpx.ASGITransport(app=build_app(), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http  # type: ignore[misc]


def assert_envelope(resp: httpx.Response, status: int, code: str) -> dict[str, object]:
    assert resp.status_code == status
    body = resp.json()
    assert set(body) == {"error"}
    err = body["error"]
    assert set(err) == {"code", "message", "request_id", "details"}
    assert err["code"] == code
    assert err["request_id"] == resp.headers["x-request-id"]
    assert isinstance(err["details"], dict)
    return err  # type: ignore[no-any-return]


async def test_not_found_http_exception(client: httpx.AsyncClient) -> None:
    err = assert_envelope(await client.get("/missing"), 404, "NOT_FOUND")
    assert err["message"] == "Project not found"


async def test_unknown_route_is_enveloped(client: httpx.AsyncClient) -> None:
    assert_envelope(await client.get("/nope"), 404, "NOT_FOUND")


async def test_method_not_allowed_is_enveloped(client: httpx.AsyncClient) -> None:
    resp = await client.post("/missing")
    assert resp.status_code == 405
    assert resp.json()["error"]["request_id"] == resp.headers["x-request-id"]


async def test_domain_error_carries_code_and_details(client: httpx.AsyncClient) -> None:
    err = assert_envelope(await client.get("/domain"), 409, "ALREADY_EXISTS")
    assert err["details"] == {"field": "name"}


async def test_domain_error_headers(client: httpx.AsyncClient) -> None:
    resp = await client.get("/limited")
    assert_envelope(resp, 429, "RATE_LIMIT_EXCEEDED")
    assert resp.headers["retry-after"] == "7"


async def test_validation_error_envelope_does_not_echo_input(client: httpx.AsyncClient) -> None:
    resp = await client.post("/items", json={"name": "confidential-text", "size": "x", "extra": 1})
    err = assert_envelope(resp, 422, "VALIDATION_ERROR")
    errors = err["details"]["errors"]  # type: ignore[index]
    assert errors
    assert {"loc", "msg", "type"} == set(errors[0])
    assert "confidential-text" not in resp.text


async def test_unhandled_error_is_generic_and_logged_with_request_id(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        resp = await client.get("/boom")
    err = assert_envelope(resp, 500, "INTERNAL_ERROR")
    assert err["message"] == "An unexpected error occurred"
    assert "secret document text" not in resp.text
    error_records = [r for r in caplog.records if r.name == "retrivex.error"]
    assert error_records and error_records[0].exc_info is not None


async def test_request_id_is_honoured_or_generated(client: httpx.AsyncClient) -> None:
    resp = await client.get("/missing", headers={"X-Request-ID": "abc-123"})
    assert resp.headers["x-request-id"] == "abc-123"
    bad = await client.get("/missing", headers={"X-Request-ID": "bad id with spaces"})
    assert len(bad.headers["x-request-id"]) == 8


async def test_access_log_line_has_no_query_string(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        await client.get("/missing?q=private-query-text")
    record = next(r for r in caplog.records if r.name == "retrivex.access")
    assert record.method == "GET"  # type: ignore[attr-defined]
    assert record.path == "/missing"  # type: ignore[attr-defined]
    assert record.status == 404  # type: ignore[attr-defined]
    assert record.levelno == logging.WARNING
    assert record.duration_ms >= 0  # type: ignore[attr-defined]
    assert "private-query-text" not in json.dumps(record.__dict__, default=str)


async def test_cors_headers_only_for_configured_origins(client: httpx.AsyncClient) -> None:
    ok = await client.get("/missing", headers={"Origin": "http://localhost:3000"})
    assert ok.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert ok.headers["access-control-allow-credentials"] == "true"
    other = await client.get("/missing", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in other.headers
