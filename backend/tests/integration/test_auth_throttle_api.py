"""Throttled sign-in requests are refused before any hashing (review section C)."""

import httpx
import pytest
from fastapi import FastAPI

from retrivex.auth import security
from retrivex.auth.throttle import AuthThrottle
from retrivex.config import Settings


@pytest.fixture
def hashes(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    app.state.auth_throttle = AuthThrottle(
        Settings(
            login_rate_limit_per_ip=3,
            login_rate_limit_per_email=2,
            register_rate_limit_per_ip_per_hour=2,
        ),
        clock=lambda: 0.0,
    )
    calls: list[str] = []
    verify, hasher = security.verify_password, security.hash_password

    def counted_verify(password: str, password_hash: str | None) -> bool:
        calls.append("verify")
        return verify(password, password_hash)

    def counted_hash(password: str) -> str:
        calls.append("hash")
        return hasher(password)

    monkeypatch.setattr(security, "verify_password", counted_verify)
    monkeypatch.setattr(security, "hash_password", counted_hash)
    return calls


def assert_throttled(response: httpx.Response) -> None:
    assert response.status_code == 429, response.text
    assert response.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
    assert int(response.headers["Retry-After"]) >= 1


async def test_login_is_throttled_by_email_then_by_address(
    client: httpx.AsyncClient, hashes: list[str]
) -> None:
    async def login(email: str) -> httpx.Response:
        body = {"email": email, "password": "wrong-password"}
        return await client.post("/api/v1/auth/login", json=body)

    assert (await login("a@example.com")).status_code == 401
    assert (await login(" A@Example.com ")).status_code == 401
    assert_throttled(await login("a@example.com"))  # third try for the address book entry
    assert_throttled(await login("b@example.com"))  # fourth request from this address
    assert hashes == ["verify", "verify"]


async def test_register_is_throttled_by_address(
    client: httpx.AsyncClient, hashes: list[str]
) -> None:
    async def register(n: int) -> httpx.Response:
        body = {"email": f"u{n}@example.com", "password": "password-123"}
        return await client.post("/api/v1/auth/register", json=body)

    assert (await register(1)).status_code == 201
    assert (await register(2)).status_code == 201
    assert_throttled(await register(3))
    assert hashes == ["hash", "hash"]
