"""Model spending is capped: per minute by calls, per day in Postgres, and by model allowlist
(review section C). The "paid" model is a stub; nothing leaves the machine."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI

from retrivex.config import Settings
from retrivex.errors import AppError
from retrivex.main import create_app
from retrivex.providers.llm.base import BaseLLM, LLMTask, Message, RawCompletion, Usage

RUN = "/api/v1/evaluate/run"
TWO_CLAIMS = {
    "question": "q?",
    "answer": "Refunds take five days. Returns are free.",
    "context_chunks": [{"text": "Refunds take five days and returns are free."}],
    "metrics": ["faithfulness"],
}


class PaidStub(BaseLLM):
    provider = "stub-paid"
    default_model = "stub"

    def __init__(self) -> None:
        self.calls = 0

    async def _complete(self, messages: list[Message], **kwargs: Any) -> RawCompletion:
        self.calls += 1
        extracting = kwargs["task"] is LLMTask.EXTRACT_CLAIMS
        text = '["Refunds take five days.", "Returns are free."]' if extracting else "yes"
        return RawCompletion(text=text, model="stub", usage=Usage(1, 1), cost_usd=0.0)


class Clock:
    now = datetime(2026, 3, 1, 23, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


@asynccontextmanager
async def serve(
    database_url: str, clock: Clock | None = None, **settings: Any
) -> AsyncIterator[tuple[FastAPI, PaidStub, httpx.AsyncClient]]:
    app = create_app(Settings(database_url=database_url, environment="test", **settings))
    app.state.llm = stub = PaidStub()
    if clock is not None:
        app.state.usage.clock = clock
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            yield app, stub, http
    finally:
        await app.state.engine.dispose()


async def sign_in(http: httpx.AsyncClient, *, register: bool = True) -> dict[str, str]:
    body = {"email": "a@example.com", "password": "password-123"}
    if register:
        assert (await http.post("/api/v1/auth/register", json=body)).status_code == 201
    token = (await http.post("/api/v1/auth/login", json=body)).json()["access_token"]
    http.cookies.clear()
    return {"Authorization": f"Bearer {token}"}


def reason(response: httpx.Response) -> str:
    return str(response.json()["error"]["details"]["reason"])


async def test_daily_cap_survives_a_restart_and_resets_at_midnight(database_url: str) -> None:
    clock = Clock()
    async with serve(database_url, clock, daily_model_call_cap=5) as (_, stub, http):
        auth = await sign_in(http)
        assert (await http.post(RUN, json=TWO_CLAIMS, headers=auth)).status_code == 200
        assert stub.calls == 3  # one extraction, two checks
        refused = await http.post(RUN, json=TWO_CLAIMS, headers=auth)
        assert (refused.status_code, reason(refused)) == (429, "daily_model_call_cap")
        assert refused.headers["Retry-After"] == "3600"
        assert stub.calls == 3
    async with serve(database_url, clock, daily_model_call_cap=5) as (_, stub, http):
        auth = await sign_in(http, register=False)
        refused = await http.post(RUN, json=TWO_CLAIMS, headers=auth)
        assert (refused.status_code, stub.calls) == (429, 0)
        jobs = (await http.get("/api/v1/jobs", headers=auth)).json()
        assert jobs["total"] == 0  # the ledger row is not a job of theirs
        clock.now = datetime(2026, 3, 2, 0, 1, tzinfo=UTC)
        assert (await http.post(RUN, json=TWO_CLAIMS, headers=auth)).status_code == 200


async def test_concurrent_charges_cannot_pass_the_cap(database_url: str) -> None:
    async with serve(database_url, daily_model_call_cap=5) as (app, _, http):
        auth = await sign_in(http)
        user_id = (await http.get("/api/v1/auth/me", headers=auth)).json()["id"]
        ledger = app.state.usage
        results = await asyncio.gather(
            *(ledger.charge(user_id, 1) for _ in range(12)), return_exceptions=True
        )
        assert sum(r is None for r in results) == 5
        assert all(r is None or isinstance(r, AppError) for r in results)
        assert await ledger.used(user_id) == 5


async def test_job_calls_count_against_the_owner(database_url: str) -> None:
    from retrivex.jobs import queue
    from retrivex.jobs.worker import JobContext, Worker

    async def handler(ctx: JobContext) -> None:
        llm = PaidStub()

        def in_a_thread() -> None:  # as the benchmark sweep does: its own event loop
            asyncio.run(llm.complete([Message("user", "x")]))

        await llm.complete([Message("user", "x")])
        await asyncio.to_thread(in_a_thread)

    async with serve(database_url) as (app, _, http):
        auth = await sign_in(http)
        user_id = (await http.get("/api/v1/auth/me", headers=auth)).json()["id"]
        async with app.state.sessionmaker() as session:
            await queue.enqueue(session, owner_id=user_id, kind="spend")
        worker = Worker(
            app.state.sessionmaker,
            app.state.settings,
            handlers={"spend": handler},
            ledger=app.state.usage,
        )
        assert await worker.run_until_idle() == 1
        assert await app.state.usage.used(user_id) == 2


async def test_a_batch_is_charged_by_its_model_calls(database_url: str) -> None:
    item = {k: TWO_CLAIMS[k] for k in ("question", "answer", "context_chunks")}
    batch = {"items": [item] * 3, "metrics": ["faithfulness"]}  # about 9 calls
    async with serve(database_url, rate_limit_per_minute=10) as (_, stub, http):
        auth = await sign_in(http)
        too_big = {**batch, "items": [item] * 4}
        refused = await http.post(f"{RUN}/batch", json=too_big, headers=auth)
        assert (refused.status_code, reason(refused)) == (400, "request_too_large_for_limit")
        assert stub.calls == 0
    async with serve(database_url, rate_limit_per_minute=10) as (_, stub, http):
        auth = await sign_in(http, register=False)
        assert (await http.post(f"{RUN}/batch", json=batch, headers=auth)).status_code == 200
        limited = await http.post(f"{RUN}/batch", json=batch, headers=auth)
        assert (limited.status_code, reason(limited)) == (429, "rate_limited")
        assert stub.calls == 9


async def test_unconfigured_models_are_refused(database_url: str) -> None:
    async with serve(
        database_url,
        llm_base_url="http://llm.invalid/v1",
        openai_api_key="sk-test",
        daily_model_call_cap=1,
    ) as (app, _, http):
        app.state.llm = None
        auth = await sign_in(http)
        other_llm = {**TWO_CLAIMS, "model": "gpt-9-ultra"}
        refused = await http.post(RUN, json=other_llm, headers=auth)
        assert (refused.status_code, reason(refused)) == (422, "model_not_allowed")
        pricey = {
            **TWO_CLAIMS,
            "metrics": ["answer_relevancy"],
            "embedding_model": "text-embedding-3-large",
        }
        refused = await http.post(RUN, json=pricey, headers=auth)
        assert (refused.status_code, reason(refused)) == (422, "model_not_allowed")
        project = await http.post("/api/v1/projects", json={"name": "p"}, headers=auth)
        url = f"/api/v1/projects/{project.json()['id']}/ai-analyze"
        too_big = await http.post(url, json={}, headers=auth)
        assert (too_big.status_code, reason(too_big)) == (400, "request_too_large_for_limit")
