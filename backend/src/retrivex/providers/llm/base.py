"""LLM protocol, result types, `complete_json` and the `get_llm` factory.

Every `LLMResult` carries `provider`, so offline (`fake`) output is always labelled. A null or
blank reply is rejected in one place (`BaseLLM.complete`) with `EmptyReplyError`.
"""

import json
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, Protocol, TypeVar
from urllib.parse import urlsplit

from pydantic import BaseModel, ValidationError

from retrivex.config import Settings, get_settings
from retrivex.cost.pricing import CHAT_PRICES
from retrivex.providers.allowlist import allowed_llm_models
from retrivex.providers.errors import (
    REASON_NOT_CONFIGURED,
    EmptyReplyError,
    ProviderError,
    ProviderUnavailable,
)
from retrivex.providers.metering import charge_model_calls, is_paid

DEFAULT_MAX_TOKENS = 1024
JSON_RETRY_REMINDER = (
    "Your previous reply was not valid JSON for the requested schema. "
    "Reply again with only the JSON object."
)


class LLMTask(StrEnum):
    """What a call is for. The fake LLM dispatches on it; later phases add members."""

    GENERIC = "generic"
    ANSWER = "answer"
    CONTEXTUALIZE_CHUNK = "contextualize_chunk"
    MULTI_QUERY = "multi_query"
    HYDE = "hyde"
    QUERY_EXPANSION = "query_expansion"
    RERANK_POINTWISE = "rerank_pointwise"
    RERANK_LISTWISE = "rerank_listwise"
    JUDGE_ANSWER = "judge_answer"
    JUDGE_CHUNKS = "judge_chunks"
    EXTRACT_CLAIMS = "extract_claims"
    VERIFY_CLAIM = "verify_claim"
    SYNTH_QA = "synth_qa"
    PROFILE_CORPUS = "profile_corpus"
    SELECT_PIPELINE = "select_pipeline"
    EXPLAIN_RECOMMENDATION = "explain_recommendation"


@dataclass(frozen=True)
class Message:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True)
class LLMResult:
    text: str
    provider: str
    model: str
    usage: Usage
    cost_usd: float | None  # None when the model has no price in the table (never guessed)
    latency_ms: float


# One dated price table lives in `cost.pricing` (D11); re-exported here for `estimate_cost`.
CHAT_PRICES_PER_MILLION = CHAT_PRICES


def estimate_cost(model: str, usage: Usage) -> float | None:
    """USD for `usage` at the table price of `model`, or None when the model is not priced."""
    price = CHAT_PRICES_PER_MILLION.get(model)
    if price is None:
        return None
    return (usage.prompt_tokens * price[0] + usage.completion_tokens * price[1]) / 1_000_000


class LLM(Protocol):
    provider: str
    default_model: str

    async def complete(
        self,
        messages: list[Message],
        *,
        task: LLMTask = LLMTask.GENERIC,
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMResult: ...


@dataclass(frozen=True)
class RawCompletion:
    """What a concrete LLM returns before the central checks (`text` may be None)."""

    text: str | None
    model: str
    usage: Usage
    cost_usd: float | None


class BaseLLM(ABC):
    """Template: times the call and rejects a null/blank reply for every implementation."""

    provider: str
    default_model: str

    def _check_model(self, model: str) -> None:  # noqa: B027  optional hook
        """Refuse a model this client may not call."""

    @abstractmethod
    async def _complete(
        self,
        messages: list[Message],
        *,
        task: LLMTask,
        model: str,
        temperature: float,
        max_tokens: int,
        json_schema: dict[str, Any] | None,
    ) -> RawCompletion: ...

    async def complete(
        self,
        messages: list[Message],
        *,
        task: LLMTask = LLMTask.GENERIC,
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        json_schema: dict[str, Any] | None = None,
    ) -> LLMResult:
        self._check_model(model or self.default_model)
        if is_paid(self.provider):
            await charge_model_calls()
        started = time.perf_counter()
        raw = await self._complete(
            messages,
            task=task,
            model=model or self.default_model,
            temperature=temperature,
            max_tokens=max_tokens,
            json_schema=json_schema,
        )
        if raw.text is None or not raw.text.strip():
            raise EmptyReplyError(provider=self.provider)
        return LLMResult(
            text=raw.text,
            provider=self.provider,
            model=raw.model,
            usage=raw.usage,
            cost_usd=raw.cost_usd,
            latency_ms=(time.perf_counter() - started) * 1000.0,
        )


M = TypeVar("M", bound=BaseModel)


@dataclass(frozen=True)
class JsonCompletion[M: BaseModel]:
    """Outcome of `complete_json`: `source` is `llm` or `fallback`; `error` says why on fallback."""

    value: M
    source: Literal["llm", "fallback"]
    error: str | None
    results: list[LLMResult] = field(default_factory=list)  # every attempt that got a reply


_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)


def parse_json_reply(text: str) -> Any:
    """`json.loads` after stripping a Markdown code fence, if any."""
    stripped = text.strip()
    match = _FENCE_RE.match(stripped)
    return json.loads(match.group(1) if match else stripped)


def _validation_summary(exc: ValidationError) -> str:
    """Field paths and error types only: the input values (document text) are left out."""
    parts = [
        f"{'.'.join(str(p) for p in err['loc']) or '<root>'}: {err['type']}" for err in exc.errors()
    ]
    return "schema validation failed (" + "; ".join(parts[:5]) + ")"


async def complete_json[M: BaseModel](
    llm: LLM,
    schema: type[M],
    messages: list[Message],
    *,
    fallback: M,
    task: LLMTask = LLMTask.GENERIC,
    model: str | None = None,
    temperature: float = 0.0,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> JsonCompletion[M]:
    """Ask for JSON matching `schema`; validate; retry once; then return `fallback`.

    The fallback is explicit: `source="fallback"` and `error` names what went wrong. A missing
    provider configuration (`ProviderUnavailable`) is not swallowed.
    """
    json_schema = schema.model_json_schema()
    attempt_messages = list(messages)
    results: list[LLMResult] = []
    last_error = "no attempt made"
    for attempt in range(2):
        try:
            result = await llm.complete(
                attempt_messages,
                task=task,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                json_schema=json_schema,
            )
        except ProviderUnavailable:
            raise
        except ProviderError as exc:
            last_error = f"{exc.reason}: {exc.message}"
        else:
            results.append(result)
            try:
                value = schema.model_validate(parse_json_reply(result.text))
            except json.JSONDecodeError:
                last_error = "reply was not valid JSON"
            except ValidationError as exc:
                last_error = _validation_summary(exc)
            else:
                return JsonCompletion(value=value, source="llm", error=None, results=results)
            if attempt == 0:
                attempt_messages = [*messages, Message("user", JSON_RETRY_REMINDER)]
    return JsonCompletion(value=fallback, source="fallback", error=last_error, results=results)


OPENAI_BASE_URL = "https://api.openai.com/v1"
OPENAI_KEY_WITHHELD = (
    "OPENAI_API_KEY is not sent to a custom RETRIVEX_LLM_BASE_URL; "
    "set RETRIVEX_LLM_API_KEY if this endpoint needs a key"
)


def is_openai_url(base_url: str) -> bool:
    """Whether OpenAI's own key may go there: the unset default, or OpenAI's host over TLS."""
    parts = urlsplit(base_url)
    return parts.scheme == "https" and parts.hostname == "api.openai.com"


def openai_key_withheld(settings: Settings) -> bool:
    """A custom endpoint, no key of its own, and an OpenAI key that must not be sent to it."""
    return (
        settings.llm_base_url is not None
        and not is_openai_url(settings.llm_base_url)
        and settings.llm_api_key is None
        and settings.openai_api_key is not None
    )


def get_llm(settings: Settings | None = None) -> LLM:
    """`openai_compat` when a base URL or an API key is set (`auto`), else the offline `fake`."""
    from retrivex.providers.llm.fake import FakeLLM
    from retrivex.providers.llm.openai_compat import OpenAICompatLLM

    cfg = settings or get_settings()
    base_url = cfg.llm_base_url or OPENAI_BASE_URL
    api_key = cfg.llm_api_key or (cfg.openai_api_key if is_openai_url(base_url) else None)
    configured = cfg.llm_base_url is not None or api_key is not None
    if cfg.llm_provider == "fake" or (cfg.llm_provider == "auto" and not configured):
        return FakeLLM()
    if not configured:
        raise ProviderUnavailable(
            "RETRIVEX_LLM_PROVIDER=openai_compat needs RETRIVEX_LLM_BASE_URL or an API key",
            reason=REASON_NOT_CONFIGURED,
        )
    return OpenAICompatLLM(
        base_url=base_url,
        api_key=api_key.get_secret_value() if api_key else None,
        default_model=cfg.llm_model,
        allowed_models=frozenset(allowed_llm_models(cfg)),
        auth_hint=OPENAI_KEY_WITHHELD if openai_key_withheld(cfg) else None,
    )
