"""Error envelope, request ids and request logging. covers: F-PRJ-11"""

import json
import logging
import uuid

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from retrivex.auth.deps import current_user
from retrivex.config import Settings
from retrivex.db.models.user import User
from retrivex.errors import AppError, ErrorCode, error_response
from retrivex.main import create_app
from retrivex.usage import RequestMeter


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


# -- a lone surrogate from the request never breaks the error response -----------------------------


@pytest.fixture
async def signed_in() -> httpx.AsyncClient:  # type: ignore[misc]
    """The real routes with authentication replaced; none of these requests reaches the database."""
    app = create_app(Settings(environment="test", run_worker=False))

    async def not_charged(calls: int) -> None:
        return None

    def fake_user(request: Request) -> User:
        user = User(id=uuid.uuid4())
        request.state.model_meter = RequestMeter(not_charged, app.state.rate_limiter, user.id)
        return user

    app.dependency_overrides[current_user] = fake_user
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http  # type: ignore[misc]


@pytest.mark.parametrize(
    ("url", "body"),
    [
        ("/api/v1/projects", '{"name": "x", "\\ud800k": 1}'),
        ("/api/v1/datasets", '{"name": "x", "\\ud800k": 1}'),
        ("/api/v1/pipelines", '{"name": "x", "nodes": [], "edges": [], "\\ud800k": 1}'),
        ("/api/v1/pipelines/validate", '{"nodes": [], "edges": [], "\\ud800k": 1}'),
    ],
)
async def test_an_unknown_key_with_a_lone_surrogate_is_422(
    signed_in: httpx.AsyncClient, url: str, body: str
) -> None:
    resp = await signed_in.post(url, content=body, headers={"content-type": "application/json"})
    assert_envelope(resp, 422, "VALIDATION_ERROR")


@pytest.mark.parametrize(
    ("url", "body"),
    [
        ("/api/v1/preview/chunking", '{"text": "x", "config": {"method": "\\ud800"}}'),
        (
            "/api/v1/rerank",
            '{"query": "q", "documents": [{"text": "a"}], "method": "bm25",'
            ' "parameters": {"\\ud800k": 1}}',
        ),
    ],
    ids=["chunk method", "rerank parameter key"],
)
async def test_an_error_that_quotes_a_lone_surrogate_is_not_a_500(
    signed_in: httpx.AsyncClient, url: str, body: str
) -> None:
    resp = await signed_in.post(url, content=body, headers={"content-type": "application/json"})
    assert resp.status_code in (400, 422), resp.text
    assert resp.json()["error"]["code"] in ("BAD_REQUEST", "VALIDATION_ERROR")


def test_surrogates_are_replaced_anywhere_in_an_error_response() -> None:
    resp = error_response(
        400, ErrorCode.BAD_REQUEST, "bad \udfff", details={"\ud800": ["a\udc00", ("\udbff",), 1]}
    )
    body = json.loads(resp.body)["error"]
    assert body["message"] == "bad \ufffd"
    assert body["details"] == {"\ufffd": ["a\ufffd", ["\ufffd"], 1]}


# -- a validation error stays small however large the request is (R6c) ----------------------------


async def test_a_body_full_of_unknown_keys_gets_a_capped_error_list(
    client: httpx.AsyncClient,
) -> None:
    body = {"name": "x", "size": 1, **{f"k{i}": 1 for i in range(5000)}}
    resp = await client.post("/items", json=body)
    err = assert_envelope(resp, 422, "VALIDATION_ERROR")
    details = err["details"]
    assert isinstance(details, dict)
    assert len(details["errors"]) == 20 and details["omitted"] == 4980
    assert len(resp.content) < 5_000


async def test_a_short_error_list_is_given_whole(client: httpx.AsyncClient) -> None:
    resp = await client.post("/items", json={"name": "x", "size": 1, "k": 1})
    err = assert_envelope(resp, 422, "VALIDATION_ERROR")
    assert err["details"] == {
        "errors": [
            {
                "loc": ["body", "k"],
                "msg": "Extra inputs are not permitted",
                "type": "extra_forbidden",
            }
        ]
    }


async def test_a_huge_unknown_key_is_echoed_cut(client: httpx.AsyncClient) -> None:
    resp = await client.post("/items", json={"name": "x", "size": 1, "k" * 100_000: 1})
    err = assert_envelope(resp, 422, "VALIDATION_ERROR")
    details = err["details"]
    assert isinstance(details, dict)
    assert details["errors"][0]["loc"] == ["body", "k" * 100 + "..."]
    assert len(resp.content) < 1_000


async def test_huge_rerank_parameter_keys_are_echoed_cut(signed_in: httpx.AsyncClient) -> None:
    body = {
        "query": "q",
        "documents": [{"text": "a"}],
        "method": "bm25",
        "parameters": {f"{i}" + "k" * 100_000: 1 for i in range(30)},
    }
    resp = await signed_in.post("/api/v1/rerank", json=body)
    assert resp.status_code == 400
    assert len(resp.content) < 5_000
