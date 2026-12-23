"""Spending limits and logs (review B3): every send is charged, a claim metric does not hide a
limit, size cap per evaluated item, provider text stays out of errors, the CLI worker's logging
and ledger. The provider is a fake HTTP transport; nothing leaves the machine.
"""

import logging
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
import respx
from pydantic import ValidationError
from sqlalchemy.exc import StatementError
from sqlalchemy.pool import NullPool
from typer.testing import CliRunner

from retrivex import cli
from retrivex.errors import AppError, ErrorCode
from retrivex.evaluation import chunk_quality, metrics
from retrivex.jobs.worker import Worker
from retrivex.logging import configure_logging
from retrivex.providers.embeddings.catalogue import find_spec
from retrivex.providers.embeddings.hosted import OPENAI_EMBEDDINGS_URL, OpenAIEmbedder
from retrivex.providers.errors import ProviderError
from retrivex.providers.llm.base import BaseLLM, Message, RawCompletion
from retrivex.providers.llm.openai_compat import OpenAICompatLLM
from retrivex.providers.metering import reset_meter, set_meter
from retrivex.safe_errors import ScrubDatabaseErrors
from retrivex.schemas.evaluate import BatchRequest, EvaluateItem, RunRequest
from retrivex.usage import cap_reached

CHAT_URL = "http://llm.test/v1/chat/completions"
MARKER = "PRIVATE-MARKER-4711"


class Meter:
    """Stands in for the daily ledger: counts, and refuses to pass `cap`."""

    def __init__(self, cap: int = 1000) -> None:
        self.cap = cap
        self.charged = 0

    async def __call__(self, calls: int) -> None:
        if self.charged + calls > self.cap:
            raise limit_error()
        self.charged += calls


def limit_error() -> AppError:
    from datetime import UTC, datetime

    return cap_reached(1, 1, datetime(2026, 3, 1, tzinfo=UTC))


@pytest.fixture
def meter() -> Iterator[Meter]:
    m = Meter()
    token = set_meter(m)
    yield m
    reset_meter(token)


async def no_sleep(seconds: float) -> None:
    return None


async def call_llm() -> object:
    llm = OpenAICompatLLM(
        base_url="http://llm.test/v1", api_key="k", default_model="m", sleep=no_sleep
    )
    return await llm.complete([Message("user", "x")])


async def call_embedder() -> object:
    embedder = OpenAIEmbedder(find_spec("text-embedding-3-small"), api_key="k", sleep=no_sleep)
    return await embedder.embed_documents(["x"])


PROVIDERS = [(CHAT_URL, call_llm), (OPENAI_EMBEDDINGS_URL, call_embedder)]


# -- retries ------------------------------------------------------------------------------------


@pytest.mark.parametrize(("url", "call"), PROVIDERS)
@respx.mock
async def test_every_send_is_charged(url: str, call: Any, meter: Meter) -> None:
    route = respx.post(url).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(ProviderError):
        await call()
    assert (route.call_count, meter.charged) == (4, 4)


@pytest.mark.parametrize(("url", "call"), PROVIDERS)
@respx.mock
async def test_a_retry_past_the_cap_is_not_sent(url: str, call: Any, meter: Meter) -> None:
    meter.cap = 2
    route = respx.post(url).respond(503)
    with pytest.raises(AppError) as err:
        await call()
    assert err.value.code is ErrorCode.RATE_LIMIT_EXCEEDED
    assert not isinstance(err.value, ProviderError)
    assert err.value.details["reason"] == "daily_model_call_cap"
    assert route.call_count == 2


# -- the provider's own text --------------------------------------------------------------------


@pytest.mark.parametrize("status", [401, 503])
@pytest.mark.parametrize("body", [{"error": {"message": MARKER}}, {"message": MARKER}])
@respx.mock
async def test_provider_text_is_not_in_the_error(status: int, body: dict[str, Any]) -> None:
    respx.post(CHAT_URL).respond(status, json=body)
    with pytest.raises(ProviderError) as err:
        await call_llm()
    assert MARKER not in err.value.message and MARKER not in str(err.value.details)
    assert f"HTTP {status}" in err.value.message and err.value.upstream_status == status


# -- size of one evaluated item ------------------------------------------------------------------


def item_with(chars: int) -> dict[str, Any]:
    half = chars // 2
    return {
        "question": "q?",
        "answer": "a",
        "context_chunks": [{"text": "x" * half}, {"text": "x" * (chars - half)}],
    }


def test_total_context_of_an_item_is_capped() -> None:
    from retrivex.schemas.evaluate import MAX_CONTEXT_CHARS

    RunRequest.model_validate(item_with(MAX_CONTEXT_CHARS))
    with pytest.raises(ValidationError, match="context"):
        RunRequest.model_validate(item_with(MAX_CONTEXT_CHARS + 1))
    with pytest.raises(ValidationError, match="context"):
        BatchRequest.model_validate({"items": [item_with(10), item_with(MAX_CONTEXT_CHARS + 1)]})
    EvaluateItem.model_validate(item_with(MAX_CONTEXT_CHARS + 1))  # stored runs are not requests


# -- a limit is not a metric error --------------------------------------------------------------


class Refused(BaseLLM):
    provider = "fake"
    default_model = "stub"

    async def _complete(self, messages: list[Message], **kwargs: Any) -> RawCompletion:
        raise limit_error()


class RefusedEmbedder:
    provider = "stub-paid"
    model_id = "stub"

    async def embed_query(self, text: str) -> list[float]:
        raise limit_error()

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        raise limit_error()


async def test_a_limit_is_raised_by_every_model_metric() -> None:
    embedder: Any = RefusedEmbedder()
    for work in (
        metrics.faithfulness(Refused(), "a claim.", ["context"]),
        metrics.context_recall(Refused(), "a claim.", ["context"]),
        metrics.answer_relevancy(embedder, "q", "a"),
        chunk_quality.score_chunks(["One. Two."], [512], embedder),
    ):
        with pytest.raises(AppError) as err:
            await work
        assert err.value.code is ErrorCode.RATE_LIMIT_EXCEEDED


# -- the standalone worker ------------------------------------------------------------------------


@pytest.fixture
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    before, level = list(root.handlers), root.level
    yield
    root.handlers[:] = before
    root.setLevel(level)


def _settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from retrivex.config import Settings

    settings = Settings(
        _env_file=None,
        environment="test",
        database_url="postgresql+asyncpg://u:p@127.0.0.1:1/none",
    )
    monkeypatch.setattr(cli, "get_settings", lambda: settings)


def test_cli_worker_scrubs_logs_and_charges_on_its_own_connections(
    monkeypatch: pytest.MonkeyPatch, restore_logging: None
) -> None:
    _settings(monkeypatch)
    seen: dict[str, Any] = {}

    async def requeue(self: Worker) -> int:
        seen["ledger"] = self.ledger
        seen["handlers"] = list(logging.getLogger().handlers)
        return 0

    async def idle(self: Worker, **kwargs: Any) -> int:
        return 0

    monkeypatch.setattr(Worker, "requeue_stale", requeue)
    monkeypatch.setattr(Worker, "run_until_idle", idle)
    result = CliRunner().invoke(cli.app, ["worker", "--once"])
    assert result.exit_code == 0, result.output
    bind = seen["ledger"].sessionmaker.kw["bind"]
    assert isinstance(bind.sync_engine.pool, NullPool)
    assert any(isinstance(f, ScrubDatabaseErrors) for h in seen["handlers"] for f in h.filters)


def test_cli_worker_does_not_print_database_values(
    monkeypatch: pytest.MonkeyPatch, restore_logging: None
) -> None:
    _settings(monkeypatch)

    async def requeue(self: Worker) -> int:
        raise StatementError(MARKER, f"SELECT {MARKER}", None, ValueError(MARKER))

    monkeypatch.setattr(Worker, "requeue_stale", requeue)
    result = CliRunner().invoke(cli.app, ["worker", "--once"])
    assert result.exit_code == 1
    assert MARKER not in result.output and MARKER not in str(result.exception)
    assert "StatementError" in result.output
    configure_logging()  # drop the handler bound to the runner's closed stream
