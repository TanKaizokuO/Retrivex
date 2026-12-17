"""Health and readiness against a real database. covers: F-PRJ-12, F-PRJ-10, F-PRJ-11"""

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from retrivex.config import Settings
from retrivex.main import create_app


async def test_ready_ok(client: httpx.AsyncClient) -> None:
    resp = await client.get("/api/v1/health/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["database"] == "connected"
    assert body["environment"] == "test"
    assert resp.headers["x-request-id"]


async def test_ready_returns_503_when_database_is_down() -> None:
    # Port 1 is never a Postgres: the probe must fail fast and report degraded.
    app = create_app(
        Settings(
            database_url="postgresql+asyncpg://retrivex:retrivex@127.0.0.1:1/retrivex",
            readiness_timeout_seconds=2.0,
        )
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/health/ready")
        live = await client.get("/api/v1/health")
    await app.state.engine.dispose()
    assert resp.status_code == 503
    assert resp.json()["status"] == "degraded"
    assert resp.json()["database"] == "disconnected"
    assert live.status_code == 200  # liveness does not touch the database


def _head_revision() -> str:
    from pathlib import Path

    from alembic.config import Config
    from alembic.script import ScriptDirectory

    backend = Path(__file__).resolve().parents[2]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "src/retrivex/db/migrations"))
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head is not None
    return head


async def test_migrations_applied(database_url: str) -> None:
    """Extensions migration ran: pgvector exists and alembic is at the latest head."""
    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as conn:
            ext = (
                await conn.execute(text("SELECT extname FROM pg_extension WHERE extname='vector'"))
            ).scalar_one_or_none()
            version = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar()
    finally:
        await engine.dispose()
    assert ext == "vector"
    assert version == _head_revision()


async def test_root_and_docs(client: httpx.AsyncClient) -> None:
    root = (await client.get("/")).json()
    assert root["name"] == "Retrivex"
    assert root["docs"] == "/api/docs"
    assert (await client.get("/api/openapi.json")).status_code == 200


async def test_unknown_route_uses_error_envelope(client: httpx.AsyncClient) -> None:
    resp = await client.get("/api/v1/nope")
    assert resp.status_code == 404
    err = resp.json()["error"]
    assert err["code"] == "NOT_FOUND"
    assert err["request_id"] == resp.headers["x-request-id"]
