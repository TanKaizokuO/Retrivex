"""`retrivex migrate` waits for a database that cannot be reached yet. covers: X-DEMO-01"""

from typing import Any

import pytest
from sqlalchemy.exc import OperationalError
from typer.testing import CliRunner

from retrivex import cli
from retrivex.config import get_settings


class _Refused(Exception):
    sqlstate = "28P01"


class _Starting(Exception):
    sqlstate = "57P03"


class _Database:
    """Stands for the engine: raises `errors` in turn, then connects."""

    def __init__(self, *errors: BaseException) -> None:
        self.errors = list(errors)
        self.attempts = 0

    def connect(self) -> "_Database":
        return self

    async def __aenter__(self) -> None:
        self.attempts += 1
        if self.errors:
            raise self.errors.pop(0)

    async def __aexit__(self, *_: object) -> None:
        return None

    async def dispose(self) -> None:
        return None


def _migrate(
    monkeypatch: pytest.MonkeyPatch, database: _Database, seconds: float = 60
) -> tuple[Any, list[str]]:
    upgraded: list[str] = []
    monkeypatch.setattr(cli, "create_unpooled_engine", lambda _: database)
    monkeypatch.setattr(cli.command, "upgrade", lambda _, head: upgraded.append(head))
    monkeypatch.setattr(cli, "MIGRATE_WAIT_SECONDS", seconds, raising=False)
    monkeypatch.setattr(cli, "MIGRATE_RETRY_SECONDS", 0.01, raising=False)
    get_settings.cache_clear()
    return CliRunner().invoke(cli.app, ["migrate"]), upgraded


def test_a_database_that_is_not_there_yet_is_waited_for(monkeypatch: pytest.MonkeyPatch) -> None:
    starting = OperationalError("connect", None, _Starting())
    database = _Database(ConnectionRefusedError(), OSError("no such host"), starting)
    result, upgraded = _migrate(monkeypatch, database)
    assert result.exit_code == 0, result.output
    assert database.attempts == 4 and upgraded == ["head"]


def test_the_wait_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    database = _Database(*[ConnectionRefusedError()] * 1000)
    result, upgraded = _migrate(monkeypatch, database, seconds=0.05)
    assert result.exit_code == 1 and upgraded == []
    assert 1 < database.attempts < 20


def test_a_refused_password_is_not_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    database = _Database(OperationalError("connect", None, _Refused()))
    result, upgraded = _migrate(monkeypatch, database)
    assert result.exit_code == 1 and upgraded == []
    assert database.attempts == 1
