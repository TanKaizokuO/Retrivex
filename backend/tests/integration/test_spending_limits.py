"""Spending limits through the real app, ledger and jobs (review B3). The provider is a fake HTTP
transport that counts what it receives, or an injected stub; nothing leaves the machine.
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import respx
from fastapi import FastAPI

import evalkit
from retrivex.config import Settings
from retrivex.errors import AppError
from retrivex.jobs import queue
from retrivex.jobs.worker import JobContext, Worker
from retrivex.main import create_app
from retrivex.providers.embeddings.base import get_embedder
from retrivex.providers.embeddings.hosted import OPENAI_EMBEDDINGS_URL
from retrivex.providers.llm.base import BaseLLM, LLMTask, Message, RawCompletion, Usage

LLM_BASE = "http://llm.invalid/v1"
CHAT_URL = f"{LLM_BASE}/chat/completions"
PREVIEW = "/api/v1/preview/chunking"
RUN = "/api/v1/evaluate/run"
DIM = 1536


@asynccontextmanager
async def serve(database_url: str, **settings: Any) -> AsyncIterator[tuple[FastAPI, Any]]:
    app = create_app(Settings(database_url=database_url, environment="test", **settings))
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            yield app, http
    finally:
        await app.state.engine.dispose()


async def sign_in(http: httpx.AsyncClient) -> dict[str, str]:
    body = {"email": "a@example.com", "password": "password-123"}
    assert (await http.post("/api/v1/auth/register", json=body)).status_code == 201
    token = (await http.post("/api/v1/auth/login", json=body)).json()["access_token"]
    http.cookies.clear()
    return {"Authorization": f"Bearer {token}"}


async def me(http: httpx.AsyncClient, auth: dict[str, str]) -> uuid.UUID:
    return uuid.UUID((await http.get("/api/v1/auth/me", headers=auth)).json()["id"])


def minute_hits(app: FastAPI) -> int:
    return sum(len(hits) for hits in app.state.rate_limiter._hits.values())


def chat(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "m",
            "choices": [{"message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        },
    )


def embeddings(request: httpx.Request) -> httpx.Response:
    """Inputs are alike in threes and unlike across them, so semantic chunking does split."""
    rows = []
    for i in range(len(json.loads(request.content)["input"])):
        vector = [0.0] * DIM
        vector[i // 3] = 1.0
        rows.append({"index": i, "embedding": vector})
    return httpx.Response(200, json={"data": rows})


class Provider:
    def __init__(self) -> None:
        self.chat = respx.post(CHAT_URL).mock(return_value=chat("A short context."))
        self.embed = respx.post(OPENAI_EMBEDDINGS_URL).mock(side_effect=embeddings)

    @property
    def calls(self) -> int:
        return int(self.chat.call_count + self.embed.call_count)


PAID = {
    "llm_base_url": LLM_BASE,
    "openai_api_key": "sk-test",
    "default_embedding_model": "text-embedding-3-small",
}


# -- the minute limit of a chunking preview ------------------------------------------------------


@respx.mock
async def test_one_sentence_per_call_is_refused_by_the_minute_limit(database_url: str) -> None:
    provider = Provider()
    body = {
        "text": "An item. " * 1999,
        "config": {
            "method": "contextual",
            "base_method": "sentence_window",
            "window_size": 1,
            "chunk_size": 8000,
        },
    }
    async with serve(database_url, **PAID) as (_, http):
        auth = await sign_in(http)
        refused = await http.post(PREVIEW, json=body, headers=auth)
        assert refused.status_code == 400, refused.text[:300]
        details = refused.json()["error"]["details"]
        assert details["reason"] == "request_too_large_for_limit"
        assert details["estimated_calls"] == 1999
        assert provider.calls == 0


TEXTS = {
    "sentences": "The ledger counts calls. Each one is charged! Is that so? " * 30,
    "tiny_sentences": "a. " * 60,
    "no_sentence_ends": "alpha beta gamma delta " * 400,
    "no_spaces": "x" * 9000,
    "log_lines": "".join(f"2026-03-01 INFO worker {i} ready\n" for i in range(150)),
    "headings": "".join(f"# Part {i}\n\nShort body {i}.\n\nMore text here\n\n" for i in range(30)),
}
CONFIGS: dict[str, dict[str, Any]] = {
    "contextual": {"method": "contextual", "chunk_size": 256, "overlap": 100},
    "contextual_window": {
        "method": "contextual",
        "base_method": "sentence_window",
        "window_size": 1,
    },
    "contextual_paragraph": {
        "method": "contextual",
        "base_method": "paragraph",
        "chunk_size": 8000,
    },
    "semantic": {"method": "semantic", "chunk_size": 200, "min_chunk_size": 10},
    "contextual_semantic": {
        "method": "contextual",
        "base_method": "semantic",
        "min_chunk_size": 10,
        "threshold_percentile": 50,
    },
}


@respx.mock
async def test_preview_counts_what_the_provider_receives(database_url: str) -> None:
    from retrivex.chunking import ChunkConfig
    from retrivex.services import call_estimates

    provider = Provider()
    limits = {"rate_limit_per_minute": 10_000, "daily_model_call_cap": 100_000}
    async with serve(database_url, **PAID, **limits) as (app, http):
        auth = await sign_in(http)
        for text_name, text in TEXTS.items():
            for config_name, config in CONFIGS.items():
                case = f"{text_name}/{config_name}"
                app.state.rate_limiter.reset()
                before = provider.calls
                done = await http.post(PREVIEW, json={"text": text, "config": config}, headers=auth)
                assert done.status_code == 200, (case, done.text[:300])
                received = provider.calls - before
                estimate = call_estimates.preview_calls(
                    app.state.settings, text, ChunkConfig(**config)
                )
                assert minute_hits(app) == max(received, 1), (case, received)
                if config_name == "contextual_semantic":  # chunks depend on the vectors
                    assert estimate <= received, (case, estimate, received)
                else:
                    assert estimate == received, (case, estimate, received)


@respx.mock
async def test_calls_the_estimate_cannot_know_stop_at_the_minute_limit(database_url: str) -> None:
    """Contextual over semantic: the number of chunks depends on the returned vectors."""
    provider = Provider()
    config = CONFIGS["contextual_semantic"]
    body = {
        "text": "".join(f"Fact number {i} stands alone. " * 6 for i in range(40)),
        "config": config,
    }
    async with serve(database_url, rate_limit_per_minute=20, **PAID) as (app, http):
        auth = await sign_in(http)
        refused = await http.post(PREVIEW, json=body, headers=auth)
        assert refused.status_code in (400, 429), refused.text[:300]
        assert 0 < provider.calls <= 20
        assert minute_hits(app) >= provider.calls


@respx.mock
async def test_a_retry_counts_against_both_limits(database_url: str) -> None:
    provider = Provider()
    provider.chat.side_effect = [httpx.Response(503), chat("ctx")]
    body = {"text": "One fact.", "config": {"method": "contextual"}}
    async with serve(database_url, **PAID) as (app, http):
        auth = await sign_in(http)
        assert (await http.post(PREVIEW, json=body, headers=auth)).status_code == 200
        assert provider.calls == minute_hits(app) == 2
        assert await app.state.usage.used(await me(http, auth)) == 2


# -- the minute limit of claim metrics ------------------------------------------------------------


class ManyClaims(BaseLLM):
    """Forty claims from any text: the user writes the text, so they can ask for this."""

    provider = "stub-paid"
    default_model = "stub"

    def __init__(self) -> None:
        self.calls = 0

    async def _complete(self, messages: list[Message], **kwargs: Any) -> RawCompletion:
        self.calls += 1
        extracting = kwargs["task"] is LLMTask.EXTRACT_CLAIMS
        text = json.dumps([f"claim {i}" for i in range(40)]) if extracting else "yes"
        return RawCompletion(text=text, model="stub", usage=Usage(1, 1), cost_usd=0.0)


ITEM = {"question": "q?", "answer": "One.", "context_chunks": [{"text": "c"}], "ground_truth": "T."}
BOTH = ["faithfulness", "context_recall"]


async def test_one_request_cannot_make_more_calls_than_the_minute_allows(
    database_url: str,
) -> None:
    body = {"items": [ITEM] * 25, "metrics": BOTH}  # estimate 100, would be 2050
    async with serve(database_url) as (app, http):
        app.state.llm = stub = ManyClaims()
        auth = await sign_in(http)
        refused = await http.post(f"{RUN}/batch", json=body, headers=auth)
        assert refused.status_code == 400, refused.text[:300]
        assert refused.json()["error"]["details"]["reason"] == "request_too_large_for_limit"
        await asyncio.sleep(0.2)  # anything left running is refused too
        assert stub.calls <= 100 <= minute_hits(app)


async def test_claim_calls_count_against_later_requests(database_url: str) -> None:
    body = {**ITEM, "metrics": ["faithfulness"]}  # estimate 2, 41 calls
    async with serve(database_url) as (app, http):
        app.state.llm = stub = ManyClaims()
        auth = await sign_in(http)
        for expected in (41, 82):
            assert (await http.post(RUN, json=body, headers=auth)).status_code == 200
            assert stub.calls == minute_hits(app) == expected
        limited = await http.post(RUN, json=body, headers=auth)
        assert limited.status_code == 429, limited.text[:300]
        assert limited.json()["error"]["details"]["reason"] == "rate_limited"
        assert int(limited.headers["Retry-After"]) >= 1
        await asyncio.sleep(0.2)
        assert stub.calls == 100


async def test_an_oversized_context_is_refused_before_any_call(database_url: str) -> None:
    body = {**ITEM, "context_chunks": [{"text": "x" * 150_000}] * 2, "metrics": BOTH}
    async with serve(database_url) as (app, http):
        app.state.llm = stub = ManyClaims()
        auth = await sign_in(http)
        refused = await http.post(RUN, json=body, headers=auth)
        assert (refused.status_code, stub.calls) == (422, 0)


# -- retries against the real ledger, in jobs -----------------------------------------------------


@respx.mock
async def test_concurrent_retries_cannot_pass_the_cap(database_url: str) -> None:
    route = respx.post(OPENAI_EMBEDDINGS_URL).respond(503, headers={"retry-after": "0"})
    async with serve(database_url, daily_model_call_cap=5, **PAID) as (app, http):
        auth = await sign_in(http)
        user_id = await me(http, auth)

        async def handler(ctx: JobContext) -> None:
            embedder = get_embedder("text-embedding-3-small", ctx.settings)
            results = await asyncio.gather(
                *(embedder.embed_query("x") for _ in range(4)), return_exceptions=True
            )
            raise next(
                r for r in results if isinstance(r, AppError) and r.code == "RATE_LIMIT_EXCEEDED"
            )

        async with app.state.sessionmaker() as session:
            job = await queue.enqueue(session, owner_id=user_id, kind="spend", max_attempts=1)
        worker = Worker(
            app.state.sessionmaker,
            app.state.settings,
            handlers={"spend": handler},
            ledger=app.state.usage,
        )
        assert await worker.run_until_idle() == 1
        assert route.call_count == 5
        assert await app.state.usage.used(user_id) == 5
        stored = (await http.get(f"/api/v1/jobs/{job.id}", headers=auth)).json()
        assert "Daily model-call cap reached" in stored["error"], stored


@respx.mock
async def test_provider_text_is_not_stored_on_the_job(database_url: str) -> None:
    respx.post(OPENAI_EMBEDDINGS_URL).respond(401, json={"error": {"message": "PRIVATE-4711"}})
    async with serve(database_url, **PAID) as (app, http):
        auth = await sign_in(http)

        async def handler(ctx: JobContext) -> None:
            await get_embedder("text-embedding-3-small", ctx.settings).embed_query("x")

        async with app.state.sessionmaker() as session:
            job = await queue.enqueue(
                session, owner_id=await me(http, auth), kind="spend", max_attempts=1
            )
        worker = Worker(app.state.sessionmaker, app.state.settings, handlers={"spend": handler})
        assert await worker.run_until_idle() == 1
        stored = (await http.get(f"/api/v1/jobs/{job.id}", headers=auth)).json()
        assert "HTTP 401" in stored["error"] and "PRIVATE-4711" not in str(stored)


def answer_or_judge(request: httpx.Request) -> httpx.Response:
    system = json.loads(request.content)["messages"][0]["content"]
    if "atomic claims" in system:
        return chat('["one claim"]')
    return chat("yes" if "supported by context" in system else "It is so [1].")


@respx.mock
async def test_cap_reached_in_the_last_item_fails_the_run(
    database_url: str, tmp_path: Path
) -> None:
    respx.post(CHAT_URL).mock(side_effect=answer_or_judge)
    settings = Settings(
        database_url=database_url,
        environment="test",
        upload_dir=str(tmp_path / "uploads"),
        llm_base_url=LLM_BASE,
        daily_model_call_cap=1000,
    )
    app = create_app(settings)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        auth = await sign_in(http)
        setup = evalkit.make_worker(app, settings)
        pid = await evalkit.make_project(http, auth, setup)
        did = await evalkit.make_dataset(http, auth, pid, evalkit.golden_lines(2)[:2])
        body = {"project_id": pid, "dataset_id": did, "config": {"generation": {}}}
        created = await http.post("/api/v1/evaluations", json=body, headers=auth)
        assert created.status_code == 202, created.text
        # Per item: one answer, then extraction and check for two claim metrics.
        short = settings.model_copy(update={"daily_model_call_cap": 9})
        assert await evalkit.make_worker(app, short).run_until_idle() == 1
        run = (await http.get(f"/api/v1/evaluations/{created.json()['id']}", headers=auth)).json()
        assert run["status"] == "failed", run["summary"]
        assert "Daily model-call cap reached" in run["error"]
    await app.state.engine.dispose()
