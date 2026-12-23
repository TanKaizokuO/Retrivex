"""Database errors never carry values into logs (review section C)."""

import json
import logging

import pytest
from sqlalchemy.exc import IntegrityError

from retrivex.config import Settings
from retrivex.db.session import create_engine
from retrivex.logging import JsonFormatter, configure_logging
from retrivex.safe_errors import describe_database_error

SECRET = "victim@example.com"


class _DriverError(Exception):
    sqlstate = "23505"


def _duplicate() -> IntegrityError:
    orig = _DriverError(f"duplicate key\nDETAIL:  Key (email)=({SECRET}) already exists.")
    return IntegrityError("INSERT INTO users VALUES ($1)", {"email": SECRET}, orig)


def test_engine_hides_bound_parameters() -> None:
    assert create_engine(Settings()).sync_engine.hide_parameters is True


@pytest.mark.parametrize("wrapped", [False, True])
def test_logged_database_error_has_no_values(
    wrapped: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging()
    try:
        try:
            raise _duplicate()
        except IntegrityError as exc:
            if not wrapped:
                raise
            raise RuntimeError(f"save failed: {exc}") from exc
    except Exception as exc:
        logging.getLogger("retrivex.error").error("unhandled: %s", exc, exc_info=True)
    out = capsys.readouterr().out
    assert SECRET not in out
    line = json.loads(out.splitlines()[-1])
    assert "IntegrityError" in line["exc"] and "test_logged_database_error" in line["exc"]


def test_other_errors_keep_their_message() -> None:
    record = logging.LogRecord("x", logging.ERROR, __file__, 1, "boom %s", ("why",), None)
    assert json.loads(JsonFormatter().format(record))["message"] == "boom why"


def test_description_is_type_and_code_only() -> None:
    assert describe_database_error(_duplicate()) == (
        "IntegrityError (SQLSTATE 23505): database error"
    )
