"""Smoke tests for the scaffold."""

import httpx
from typer.testing import CliRunner

from retrivex import __version__
from retrivex.cli import app as cli_app
from retrivex.main import create_app


async def test_health_ok() -> None:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"
    assert resp.json()["version"] == __version__


def test_cli_version() -> None:
    result = CliRunner().invoke(cli_app, ["version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == __version__
