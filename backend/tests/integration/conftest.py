"""Integration fixtures: real Postgres + pgvector via RETRIVEX_TEST_DATABASE_URL (make test-int)."""

import os
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from retrivex.config import Settings
from retrivex.main import create_app

BACKEND_DIR = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
SKIP_REASON = (
    "RETRIVEX_TEST_DATABASE_URL is not set: integration tests were SKIPPED. "
    "Run `make test-int` (starts Postgres + pgvector and sets the variable)."
)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Everything under tests/integration carries the `integration` marker."""
    for item in items:
        if HERE in Path(str(item.path)).parents:
            item.add_marker(pytest.mark.integration)


def _test_url() -> str | None:
    return os.environ.get("RETRIVEX_TEST_DATABASE_URL") or None


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """Test DB URL, migrated to head once per session."""
    url = _test_url()
    if url is None:
        pytest.skip(SKIP_REASON)
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "src/retrivex/db/migrations"))
    config.attributes["sqlalchemy_url"] = url
    command.upgrade(config, "head")
    yield url


@pytest.fixture(autouse=True)
async def _truncate_tables(request: pytest.FixtureRequest) -> AsyncIterator[None]:
    """Empty every application table between tests (alembic_version is kept)."""
    url = request.getfixturevalue("database_url")  # skips loudly when the variable is unset
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            rows = await conn.execute(
                text(
                    "SELECT tablename FROM pg_tables "
                    "WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
                )
            )
            names = [f'"{row[0]}"' for row in rows]
            if names:
                await conn.execute(text(f"TRUNCATE {', '.join(names)} RESTART IDENTITY CASCADE"))
        yield
    finally:
        await engine.dispose()


@pytest.fixture
def app(database_url: str) -> FastAPI:
    return create_app(Settings(database_url=database_url, environment="test"))


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield http
    await app.state.engine.dispose()


@pytest.fixture
def signup(client: httpx.AsyncClient):  # type: ignore[no-untyped-def]
    """Register + log in a user; returns Bearer headers (the client's cookie jar is not used)."""

    async def _signup(
        email: str = "a@example.com", password: str = "password-123"
    ) -> dict[str, str]:
        reg = await client.post(
            "/api/v1/auth/register", json={"email": email, "password": password}
        )
        assert reg.status_code == 201, reg.text
        login = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert login.status_code == 200, login.text
        client.cookies.clear()
        return {"Authorization": f"Bearer {login.json()['access_token']}"}

    return _signup


@pytest.fixture
def make_worker(app: FastAPI, database_url: str):  # type: ignore[no-untyped-def]
    """Build a Worker on the app's sessionmaker with its own (isolated) handler registry."""
    from retrivex.jobs.worker import Handler, Worker

    def _make(handlers: dict[str, Handler] | None = None, **overrides: float) -> Worker:
        settings = Settings(
            database_url=database_url,
            environment="test",
            job_backoff_base_seconds=overrides.pop("job_backoff_base_seconds", 0),
            job_heartbeat_interval_seconds=overrides.pop("job_heartbeat_interval_seconds", 0.2),
            **overrides,  # type: ignore[arg-type]
        )
        return Worker(
            app.state.sessionmaker, settings, handlers=handlers if handlers is not None else {}
        )

    return _make


@pytest.fixture
def user_id_of(client: httpx.AsyncClient):  # type: ignore[no-untyped-def]
    async def _id(headers: dict[str, str]) -> str:
        return (await client.get("/api/v1/auth/me", headers=headers)).json()["id"]

    return _id
