"""Auth, ownership helper and rate limiting. covers: X-AUTH-01, X-RL-01"""

import uuid
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import APIRouter, Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from retrivex.auth.security import create_token
from retrivex.config import Settings
from retrivex.main import create_app
from retrivex.ratelimit import limit_model_calls

CREDS = {"email": "Alice@Example.com", "password": "password-123"}


async def test_register_login_me_logout_with_cookie(client: httpx.AsyncClient) -> None:
    reg = await client.post("/api/v1/auth/register", json=CREDS)
    assert reg.status_code == 201
    assert reg.json()["email"] == "alice@example.com"
    assert reg.json()["role"] == "user"
    assert "password" not in reg.text

    login = await client.post("/api/v1/auth/login", json=CREDS)
    assert login.status_code == 200
    cookie = login.headers["set-cookie"].lower()
    assert "retrivex_session=" in cookie
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert "max-age=604800" in cookie

    me = await client.get("/api/v1/auth/me")  # cookie jar carries the session
    assert me.status_code == 200 and me.json()["email"] == "alice@example.com"

    out = await client.post("/api/v1/auth/logout")
    assert out.status_code == 200
    client.cookies.clear()
    assert (await client.get("/api/v1/auth/me")).status_code == 401


async def test_bearer_header_is_accepted(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    me = await client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 200


async def test_unauthenticated_and_bad_tokens_get_401(client: httpx.AsyncClient) -> None:
    for path in ("/api/v1/auth/me", "/api/v1/projects"):
        resp = await client.get(path)
        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "AUTHENTICATION_REQUIRED"
    bad = await client.get("/api/v1/auth/me", headers={"Authorization": "Bearer nonsense"})
    assert bad.status_code == 401


async def test_expired_token_gets_token_expired(client: httpx.AsyncClient, signup) -> None:  # type: ignore[no-untyped-def]
    headers = await signup()
    me = (await client.get("/api/v1/auth/me", headers=headers)).json()
    token = create_token(Settings(), uuid.UUID(me["id"]), now=datetime.now(UTC) - timedelta(days=8))
    resp = await client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "TOKEN_EXPIRED"


async def test_login_failures_are_uniform(client: httpx.AsyncClient) -> None:
    await client.post("/api/v1/auth/register", json=CREDS)
    wrong = await client.post(
        "/api/v1/auth/login", json={"email": CREDS["email"], "password": "nope-nope-nope"}
    )
    unknown = await client.post(
        "/api/v1/auth/login", json={"email": "ghost@example.com", "password": "password-123"}
    )
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["error"]["code"] == unknown.json()["error"]["code"] == "INVALID_CREDENTIALS"
    assert wrong.json()["error"]["message"] == unknown.json()["error"]["message"]


async def test_register_validation_and_duplicates(client: httpx.AsyncClient) -> None:
    assert (await client.post("/api/v1/auth/register", json=CREDS)).status_code == 201
    dup = await client.post(
        "/api/v1/auth/register", json={**CREDS, "email": CREDS["email"].upper()}
    )
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "ALREADY_EXISTS"
    short = await client.post(
        "/api/v1/auth/register", json={"email": "b@example.com", "password": "short"}
    )
    assert short.status_code == 422
    bad_email = await client.post(
        "/api/v1/auth/register", json={"email": "not-an-email", "password": "password-123"}
    )
    assert bad_email.status_code == 422
    extra = await client.post("/api/v1/auth/register", json={**CREDS, "role": "admin"})
    assert extra.status_code == 422


async def test_registration_can_be_disabled(database_url: str) -> None:
    app = create_app(
        Settings(database_url=database_url, environment="test", allow_registration=False)
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        resp = await c.post("/api/v1/auth/register", json=CREDS)
    await app.state.engine.dispose()
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "PERMISSION_DENIED"


async def test_passwords_are_stored_as_argon2(client: httpx.AsyncClient, database_url: str) -> None:
    await client.post("/api/v1/auth/register", json=CREDS)
    engine = create_async_engine(database_url)
    async with engine.connect() as conn:
        stored = (await conn.execute(text("SELECT password_hash, role FROM users"))).one()
    await engine.dispose()
    assert stored.password_hash.startswith("$argon2id$")
    assert "password-123" not in stored.password_hash
    assert stored.role == "user"


def _app_with_limited_route(database_url: str, limit: int) -> FastAPI:
    app = create_app(
        Settings(database_url=database_url, environment="test", rate_limit_per_minute=limit)
    )
    router = APIRouter()

    @router.post("/api/v1/_probe", dependencies=[Depends(limit_model_calls)])
    async def probe() -> dict[str, bool]:
        return {"ok": True}

    app.include_router(router)
    return app


async def test_101st_call_in_a_minute_is_429(database_url: str) -> None:
    app = _app_with_limited_route(database_url, 100)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        await c.post("/api/v1/auth/register", json=CREDS)
        token = (await c.post("/api/v1/auth/login", json=CREDS)).json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        for _ in range(100):
            assert (await c.post("/api/v1/_probe", headers=headers)).status_code == 200
        over = await c.post("/api/v1/_probe", headers=headers)
        # a different user is unaffected
        await c.post("/api/v1/auth/register", json={**CREDS, "email": "bob@example.com"})
        token2 = (
            await c.post("/api/v1/auth/login", json={**CREDS, "email": "bob@example.com"})
        ).json()["access_token"]
        other = await c.post("/api/v1/_probe", headers={"Authorization": f"Bearer {token2}"})
        c.cookies.clear()
        anon = await c.post("/api/v1/_probe")
    await app.state.engine.dispose()
    assert over.status_code == 429
    body = over.json()["error"]
    assert body["code"] == "RATE_LIMIT_EXCEEDED"
    assert body["details"]["reason"] == "rate_limited"
    assert int(over.headers["retry-after"]) >= 1
    assert other.status_code == 200
    assert anon.status_code == 401


SECRET = "a-long-random-production-secret-of-enough-length"
DEMO = {"email": "Demo@Retrivex.local", "password": "retrivex-demo"}


async def test_the_published_demo_password_is_refused_in_production(
    database_url: str, client: httpx.AsyncClient
) -> None:
    # The row exists, as it does after a demo seed.
    assert (await client.post("/api/v1/auth/register", json=DEMO)).status_code == 201
    assert (await client.post("/api/v1/auth/login", json=DEMO)).status_code == 200

    for allowed, status in ((False, 401), (True, 200)):
        app = create_app(
            Settings(
                database_url=database_url,
                environment="production",
                secret_key=SECRET,
                allow_demo_credentials=allowed,
            )
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://test") as http:
            login = await http.post("/api/v1/auth/login", json=DEMO)
        await app.state.engine.dispose()
        assert login.status_code == status, login.text
        if not allowed:
            assert login.json()["error"]["code"] == "INVALID_CREDENTIALS"
            assert "set-cookie" not in login.headers


async def test_a_secure_session_reads_only_the_host_cookie(database_url: str) -> None:
    app = create_app(
        Settings(database_url=database_url, environment="production", secret_key=SECRET)
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://test") as http:
        assert (await http.post("/api/v1/auth/register", json=CREDS)).status_code == 201
        login = await http.post("/api/v1/auth/login", json=CREDS)
        cookie = login.headers["set-cookie"]
        assert cookie.startswith("__Host-retrivex_session=") and "Secure" in cookie
        assert (await http.get("/api/v1/auth/me")).status_code == 200

        token = login.json()["access_token"]
        http.cookies.clear()
        # The name a sibling subdomain could plant is not read, even with a good token in it.
        planted = await http.get("/api/v1/auth/me", headers={"cookie": f"retrivex_session={token}"})
        assert planted.status_code == 401
        # A planted plain cookie beside the real one changes nothing, so sign-in cannot loop.
        both = f"retrivex_session=junk; __Host-retrivex_session={token}"
        assert (await http.get("/api/v1/auth/me", headers={"cookie": both})).status_code == 200

        out = await http.post("/api/v1/auth/logout")
        removal = out.headers["set-cookie"]
        assert removal.startswith('__Host-retrivex_session="";')
        assert "Secure" in removal and "Max-Age=0" in removal and "Path=/" in removal
    await app.state.engine.dispose()
