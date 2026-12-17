"""create-user CLI. covers: X-AUTH-01"""

import asyncio

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from typer.testing import CliRunner

from retrivex.cli import app as cli_app
from retrivex.config import get_settings


def _run(args: list[str]):  # type: ignore[no-untyped-def]
    return CliRunner().invoke(cli_app, args)


async def test_create_user_cli(
    client: httpx.AsyncClient,
    database_url: str,
    monkeypatch,  # type: ignore[no-untyped-def]
) -> None:
    monkeypatch.setenv("RETRIVEX_DATABASE_URL", database_url)
    get_settings.cache_clear()
    try:
        ok = await asyncio.to_thread(
            _run,
            ["create-user", "--email", "Root@Example.com", "--password", "password-123", "--admin"],
        )
        assert ok.exit_code == 0, ok.output
        dup = await asyncio.to_thread(
            _run, ["create-user", "--email", "root@example.com", "--password", "password-123"]
        )
        assert dup.exit_code == 1
        weak = await asyncio.to_thread(
            _run, ["create-user", "--email", "weak@example.com", "--password", "x"]
        )
        assert weak.exit_code == 1
    finally:
        get_settings.cache_clear()

    engine = create_async_engine(database_url)
    async with engine.connect() as conn:
        rows = (await conn.execute(text("SELECT email, role FROM users"))).all()
    await engine.dispose()
    assert [(r.email, r.role) for r in rows] == [("root@example.com", "admin")]

    login = await client.post(
        "/api/v1/auth/login", json={"email": "root@example.com", "password": "password-123"}
    )
    assert login.status_code == 200 and login.json()["user"]["role"] == "admin"
