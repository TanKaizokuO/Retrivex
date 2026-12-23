"""Two registrations of one address at once, and driver errors on real Postgres."""

import asyncio
import logging

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text

from retrivex.logging import configure_logging
from retrivex.services import users


async def test_simultaneous_duplicate_registration_is_409(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    barrier = asyncio.Barrier(2)
    real = users.get_user_by_email

    async def both_miss(session, email):  # type: ignore[no-untyped-def]
        found = await real(session, email)
        await barrier.wait()  # both requests have looked before either inserts
        return found

    monkeypatch.setattr(users, "get_user_by_email", both_miss)
    body = {"email": "twin@example.com", "password": "password-123"}
    first, second = await asyncio.gather(
        client.post("/api/v1/auth/register", json=body),
        client.post("/api/v1/auth/register", json=body),
    )
    assert sorted([first.status_code, second.status_code]) == [201, 409]
    refused = first if first.status_code == 409 else second
    assert refused.json()["error"]["code"] == "ALREADY_EXISTS"


async def test_driver_error_values_are_not_logged(
    app: FastAPI, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = "sk-very-private"
    configure_logging()  # bind the handler to the captured stdout
    try:
        async with app.state.sessionmaker() as session:
            await session.execute(text("SELECT CAST(:v AS integer)"), {"v": secret})
    except Exception:
        logging.getLogger("retrivex.error").exception("query failed")
    else:
        pytest.fail("the cast should have failed")
    finally:
        await app.state.engine.dispose()
    out = capsys.readouterr().out
    assert "query failed" in out and secret not in out
