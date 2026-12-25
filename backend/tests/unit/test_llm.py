"""LLM gateway: fake handlers, OpenAI-compatible transport, `complete_json`, `get_llm`."""

# covers: F-QRY-04, X-OFF-01

import json
from typing import Any

import httpx
import pytest
import respx
from pydantic import BaseModel, ConfigDict

from retrivex.config import Settings
from retrivex.main import create_app
from retrivex.providers.errors import (
    REASON_NOT_CONFIGURED,
    EmptyReplyError,
    ProviderError,
    ProviderUnavailable,
)
from retrivex.providers.llm.base import (
    LLM,
    BaseLLM,
    LLMTask,
    Message,
    RawCompletion,
    Usage,
    complete_json,
    estimate_cost,
    get_llm,
    parse_json_reply,
)
from retrivex.providers.llm.fake import (
    FAKE_HANDLERS,
    FakeLLM,
    build_answer_prompt,
    extractive_answer,
    parse_answer_prompt,
)
from retrivex.providers.llm.openai_compat import OpenAICompatLLM

CHAT_URL = "https://llm.example.test/v1/chat/completions"


@pytest.fixture(autouse=True)
def _no_provider_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "OPENAI_API_KEY",
        "COHERE_API_KEY",
        "RETRIVEX_OPENAI_API_KEY",
        "RETRIVEX_COHERE_API_KEY",
        "RETRIVEX_LLM_BASE_URL",
        "RETRIVEX_LLM_API_KEY",
        "RETRIVEX_LLM_PROVIDER",
    ):
        monkeypatch.delenv(name, raising=False)


def settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[call-arg]


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def compat(**kwargs: Any) -> OpenAICompatLLM:
    kwargs.setdefault("sleep", Sleeps())
    return OpenAICompatLLM(
        base_url="https://llm.example.test/v1",
        api_key="sk-llm",
        default_model="gpt-4o-mini",
        **kwargs,
    )


def chat_reply(content: str | None, *, model: str = "gpt-4o-mini") -> dict[str, Any]:
    return {
        "model": model,
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
    }


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str
    score: float


FALLBACK = Answer(label="unknown", score=0.0)


class Scripted(BaseLLM):
    """An LLM that replays scripted replies (a str, None, or an exception to raise)."""

    provider = "scripted"
    default_model = "scripted-1"

    def __init__(self, *replies: str | Exception | None) -> None:
        self.replies = list(replies)
        self.seen: list[list[Message]] = []
        self.schemas: list[dict[str, Any] | None] = []

    async def _complete(
        self,
        messages: list[Message],
        *,
        task: LLMTask,
        model: str,
        temperature: float,
        max_tokens: int,
        json_schema: dict[str, Any] | None,
    ) -> RawCompletion:
        self.seen.append(messages)
        self.schemas.append(json_schema)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return RawCompletion(text=reply, model=model, usage=Usage(1, 1), cost_usd=None)


USER = [Message("user", "classify this")]


# ---------------------------------------------------------------- fake LLM


async def test_fake_generic_echoes_the_first_user_line_and_is_labelled() -> None:
    result = await FakeLLM().complete(
        [Message("system", "be brief"), Message("user", "first line\nsecond line")]
    )
    assert result.text == "first line"
    assert (result.provider, result.model, result.cost_usd) == ("fake", "fake", 0.0)
    assert result.usage.total_tokens > 0
    assert result.latency_ms >= 0


async def test_fake_answer_is_extractive_from_the_context() -> None:
    context = (
        "Paris is the capital of France. Bananas are yellow. "
        "The Eiffel Tower is located in Paris, the French capital. Rain is wet."
    )
    prompt = build_answer_prompt("What is the capital of France?", context)
    result = await FakeLLM().complete([Message("user", prompt)], task=LLMTask.ANSWER)
    assert result.provider == "fake"
    assert "Paris is the capital of France." in result.text
    assert "Bananas" not in result.text
    assert "Rain" not in result.text


def test_extractive_answer_picks_top_two_in_source_order() -> None:
    context = "Alpha beta. Gamma delta. Beta gamma epsilon. Zeta."
    assert extractive_answer("beta gamma delta", context) == "Gamma delta. Beta gamma epsilon."
    assert "No context" in extractive_answer("anything", "")


def test_parse_answer_prompt_round_trips() -> None:
    question, context = parse_answer_prompt(build_answer_prompt("Why?", "line one\nline two"))
    assert (question, context) == ("Why?", "line one\nline two")
    assert parse_answer_prompt("no markers at all") == ("", "")


async def test_fake_answer_without_context_still_returns_text() -> None:
    result = await FakeLLM().complete([Message("user", "Question: hi?")], task=LLMTask.ANSWER)
    assert result.text


async def test_fake_task_without_handler_is_an_explicit_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(FAKE_HANDLERS, LLMTask.ANSWER)
    with pytest.raises(ProviderError) as err:
        await FakeLLM().complete(USER, task=LLMTask.ANSWER)
    assert err.value.reason == "no_fake_handler"


async def test_fake_blank_reply_is_rejected_centrally(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(FAKE_HANDLERS, LLMTask.GENERIC, lambda _messages: "  ")
    with pytest.raises(EmptyReplyError):
        await FakeLLM().complete(USER)


# ---------------------------------------------------------------- OpenAI-compatible


@respx.mock
async def test_compat_request_and_result() -> None:
    route = respx.post(CHAT_URL).respond(json=chat_reply("hello there"))
    result = await compat().complete(
        [Message("system", "s"), Message("user", "u")], temperature=0.2, max_tokens=50
    )
    assert result.text == "hello there"
    assert (result.provider, result.model) == ("openai_compat", "gpt-4o-mini")
    assert result.usage == Usage(1000, 500)
    assert result.cost_usd == pytest.approx((1000 * 0.15 + 500 * 0.60) / 1_000_000)
    request = route.calls.last.request
    assert request.headers["authorization"] == "Bearer sk-llm"
    body = json.loads(request.content)
    assert body["model"] == "gpt-4o-mini"
    assert body["temperature"] == 0.2
    assert body["max_tokens"] == 50
    assert body["messages"] == [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
    ]
    assert "response_format" not in body


@respx.mock
async def test_compat_uses_json_mode_when_a_schema_is_given() -> None:
    route = respx.post(CHAT_URL).respond(json=chat_reply('{"label":"a","score":1}'))
    await compat().complete(USER, json_schema=Answer.model_json_schema())
    body = json.loads(route.calls.last.request.content)
    assert body["response_format"] == {"type": "json_object"}
    assert "JSON" in body["messages"][-1]["content"]
    assert "label" in body["messages"][-1]["content"]


@respx.mock
async def test_compat_without_key_sends_no_authorization_header() -> None:
    route = respx.post("http://localhost:11434/v1/chat/completions").respond(
        json=chat_reply("ok", model="llama3")
    )
    llm = OpenAICompatLLM(
        base_url="http://localhost:11434/v1/", api_key=None, default_model="llama3"
    )
    result = await llm.complete(USER)
    assert "authorization" not in route.calls.last.request.headers
    assert result.cost_usd is None  # unpriced model: unknown, not guessed


@respx.mock
async def test_compat_retries_429_with_backoff() -> None:
    sleeps = Sleeps()
    route = respx.post(CHAT_URL).mock(
        side_effect=[
            httpx.Response(429),
            httpx.Response(500),
            httpx.Response(200, json=chat_reply("done")),
        ]
    )
    result = await compat(sleep=sleeps, backoff=1.0).complete(USER)
    assert result.text == "done"
    assert route.call_count == 3
    assert sleeps.calls == [1.0, 2.0]


@respx.mock
async def test_compat_exhausted_retries_raise_provider_error() -> None:
    route = respx.post(CHAT_URL).respond(503)
    with pytest.raises(ProviderError) as err:
        await compat().complete(USER)
    assert route.call_count == 4
    assert err.value.upstream_status == 503


@pytest.mark.parametrize("content", [None, "", "   \n"])
@respx.mock
async def test_null_or_blank_reply_raises_empty_reply_error(content: str | None) -> None:
    respx.post(CHAT_URL).respond(json=chat_reply(content))
    with pytest.raises(EmptyReplyError) as err:
        await compat().complete(USER)
    assert err.value.reason == "empty_reply"
    assert err.value.details["provider"] == "openai_compat"


@respx.mock
async def test_missing_choices_is_an_invalid_response() -> None:
    respx.post(CHAT_URL).respond(json={"choices": []})
    with pytest.raises(ProviderError) as err:
        await compat().complete(USER)
    assert err.value.reason == "invalid_response"


def test_estimate_cost() -> None:
    assert estimate_cost("gpt-4o", Usage(1_000_000, 1_000_000)) == pytest.approx(12.5)
    assert estimate_cost("fake", Usage(5, 5)) == 0.0
    assert estimate_cost("mystery-model", Usage(5, 5)) is None


# ---------------------------------------------------------------- complete_json


async def test_complete_json_returns_the_validated_value() -> None:
    llm = Scripted('{"label": "spam", "score": 0.9}')
    out = await complete_json(llm, Answer, USER, fallback=FALLBACK)
    assert out.value == Answer(label="spam", score=0.9)
    assert (out.source, out.error) == ("llm", None)
    assert len(out.results) == 1
    assert llm.schemas[0] == Answer.model_json_schema()


async def test_complete_json_accepts_a_code_fenced_reply() -> None:
    llm = Scripted('```json\n{"label": "ok", "score": 1}\n```')
    out = await complete_json(llm, Answer, USER, fallback=FALLBACK)
    assert (out.value.label, out.source) == ("ok", "llm")


def test_parse_json_reply() -> None:
    assert parse_json_reply('  {"a": 1} ') == {"a": 1}
    with pytest.raises(json.JSONDecodeError):
        parse_json_reply("not json")


async def test_complete_json_retries_once_then_succeeds() -> None:
    llm = Scripted("sorry, here you go: nope", '{"label": "b", "score": 2}')
    out = await complete_json(llm, Answer, USER, fallback=FALLBACK)
    assert (out.value.label, out.source, out.error) == ("b", "llm", None)
    assert len(llm.seen) == 2
    assert llm.seen[1][-1].role == "user"
    assert "JSON" in llm.seen[1][-1].content
    assert len(out.results) == 2


async def test_complete_json_falls_back_on_invalid_json() -> None:
    llm = Scripted("not json", "still not json")
    out = await complete_json(llm, Answer, USER, fallback=FALLBACK)
    assert out.value is FALLBACK
    assert out.source == "fallback"
    assert out.error == "reply was not valid JSON"
    assert len(llm.seen) == 2  # one retry, no more


async def test_complete_json_falls_back_on_schema_mismatch_without_leaking_values() -> None:
    secret = "TOPSECRET-DOCUMENT-TEXT"
    llm = Scripted(
        json.dumps({"label": 5, "score": secret}), json.dumps({"label": "x", "extra": secret})
    )
    out = await complete_json(llm, Answer, USER, fallback=FALLBACK)
    assert out.source == "fallback"
    assert out.error is not None
    assert "validation failed" in out.error
    assert secret not in out.error


async def test_complete_json_treats_a_null_reply_as_a_failed_attempt() -> None:
    llm = Scripted(None, '{"label": "late", "score": 1}')
    out = await complete_json(llm, Answer, USER, fallback=FALLBACK)
    assert (out.value.label, out.source) == ("late", "llm")


async def test_complete_json_null_replies_twice_fall_back_with_reason() -> None:
    out = await complete_json(Scripted(None, ""), Answer, USER, fallback=FALLBACK)
    assert out.source == "fallback"
    assert out.error is not None
    assert out.error.startswith("empty_reply")
    assert out.results == []


async def test_complete_json_provider_error_falls_back_but_missing_config_propagates() -> None:
    boom = ProviderError("down", provider="scripted", reason="upstream_error")
    out = await complete_json(Scripted(boom, boom), Answer, USER, fallback=FALLBACK)
    assert out.source == "fallback"
    assert out.error == "upstream_error: down"
    unavailable = ProviderUnavailable("no key", reason="missing_api_key")
    with pytest.raises(ProviderUnavailable):
        await complete_json(Scripted(unavailable), Answer, USER, fallback=FALLBACK)


async def test_complete_json_with_the_fake_llm_reports_fallback_explicitly() -> None:
    out = await complete_json(FakeLLM(), Answer, USER, fallback=FALLBACK)
    assert out.source == "fallback"
    assert out.value is FALLBACK
    assert all(r.provider == "fake" for r in out.results)


# ---------------------------------------------------------------- factory


def test_get_llm_defaults_to_fake_without_configuration() -> None:
    llm: LLM = get_llm(settings())
    assert isinstance(llm, FakeLLM)
    assert llm.provider == "fake"


def test_get_llm_picks_openai_compat_from_base_url_or_key() -> None:
    assert isinstance(get_llm(settings(llm_base_url="http://localhost:1234/v1")), OpenAICompatLLM)
    by_key = get_llm(settings(openai_api_key="sk-x", llm_model="gpt-4o"))
    assert isinstance(by_key, OpenAICompatLLM)
    assert by_key.default_model == "gpt-4o"


@pytest.mark.parametrize(
    ("base_url", "own_key", "sent", "withheld"),
    [
        (None, None, "sk-openai", False),
        ("https://api.openai.com/v1", None, "sk-openai", False),
        ("http://api.openai.com/v1", None, None, True),  # never over plain http
        ("https://api.openai.com.example/v1", None, None, True),
        ("http://localhost:11434/v1", None, None, True),
        ("https://llm.example/v1", "sk-own", "sk-own", False),
    ],
)
async def test_the_openai_key_is_not_sent_to_a_custom_endpoint(
    base_url: str | None, own_key: str | None, sent: str | None, withheld: bool
) -> None:
    llm = get_llm(settings(llm_base_url=base_url, llm_api_key=own_key, openai_api_key="sk-openai"))
    assert isinstance(llm, OpenAICompatLLM)
    url = (base_url or "https://api.openai.com/v1") + "/chat/completions"
    with respx.mock:
        route = respx.post(url).respond(401)
        with pytest.raises(ProviderError) as caught:
            await llm.complete(USER)
    authorization = route.calls.last.request.headers.get("authorization")
    assert authorization == (f"Bearer {sent}" if sent else None)
    # A setup that relied on the old fallback is told which setting to use.
    assert ("RETRIVEX_LLM_API_KEY" in caught.value.message) is withheld
    assert "sk-openai" not in caught.value.message
    assert caught.value.upstream_status == 401


def test_a_custom_endpoint_with_only_the_openai_key_warns_at_startup(
    capsys: pytest.CaptureFixture[str],
) -> None:
    create_app(settings(llm_base_url="http://localhost:1234/v1", openai_api_key="sk-openai"))
    out = capsys.readouterr().out
    assert "OPENAI_API_KEY is not sent" in out
    assert "sk-openai" not in out


def test_get_llm_fake_wins_when_forced() -> None:
    assert isinstance(get_llm(settings(llm_provider="fake", openai_api_key="sk-x")), FakeLLM)


def test_get_llm_forced_openai_compat_without_config_is_an_error() -> None:
    with pytest.raises(ProviderUnavailable) as err:
        get_llm(settings(llm_provider="openai_compat"))
    assert err.value.reason == REASON_NOT_CONFIGURED
