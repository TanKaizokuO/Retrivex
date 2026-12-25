"""OpenAI-compatible chat completions over httpx (OpenAI, LiteLLM, Ollama, vLLM, ...)."""

import asyncio
import json
from typing import Any

from retrivex.providers.allowlist import model_not_allowed
from retrivex.providers.errors import ProviderError
from retrivex.providers.http import (
    DEFAULT_BACKOFF_SECONDS,
    DEFAULT_RETRIES,
    Sleep,
    post_json,
)
from retrivex.providers.llm.base import (
    BaseLLM,
    LLMTask,
    Message,
    RawCompletion,
    Usage,
    estimate_cost,
)

LLM_TIMEOUT_SECONDS = 60.0


class OpenAICompatLLM(BaseLLM):
    provider = "openai_compat"

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str | None,
        default_model: str,
        timeout: float = LLM_TIMEOUT_SECONDS,
        retries: int = DEFAULT_RETRIES,
        backoff: float = DEFAULT_BACKOFF_SECONDS,
        sleep: Sleep = asyncio.sleep,
        allowed_models: frozenset[str] | None = None,
        auth_hint: str | None = None,
    ) -> None:
        self._allowed = allowed_models
        self._auth_hint = auth_hint  # what to say when the endpoint refuses the credentials
        self.default_model = default_model
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._api_key = api_key
        self._timeout = timeout
        self._retries = retries
        self._backoff = backoff
        self._sleep = sleep

    def _check_model(self, model: str) -> None:
        if self._allowed is not None and model not in self._allowed:
            raise model_not_allowed("LLM", model, sorted(self._allowed))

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
        wire = [{"role": m.role, "content": m.content} for m in messages]
        payload: dict[str, Any] = {
            "model": model,
            "messages": wire,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_schema is not None:
            # JSON mode needs the word "JSON" in the prompt; the schema tells the model the shape.
            payload["response_format"] = {"type": "json_object"}
            wire.append(
                {
                    "role": "system",
                    "content": "Reply with a single JSON object matching this JSON schema: "
                    + json.dumps(json_schema, separators=(",", ":")),
                }
            )
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        try:
            body = await post_json(
                self._url,
                provider=self.provider,
                headers=headers,
                payload=payload,
                timeout=self._timeout,
                retries=self._retries,
                backoff=self._backoff,
                sleep=self._sleep,
            )
        except ProviderError as exc:
            if self._auth_hint is None or exc.upstream_status not in (401, 403):
                raise
            raise ProviderError(
                f"{exc.message}. {self._auth_hint}",
                provider=self.provider,
                reason=exc.reason,
                upstream_status=exc.upstream_status,
            ) from exc
        return self._parse(body, model)

    def _parse(self, body: dict[str, Any], model: str) -> RawCompletion:
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ProviderError(
                "chat response has no choices", provider=self.provider, reason="invalid_response"
            )
        message = choices[0].get("message")
        content = message.get("content") if isinstance(message, dict) else None
        raw_usage = body.get("usage")
        usage_map: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
        prompt = usage_map.get("prompt_tokens")
        completion = usage_map.get("completion_tokens")
        reported = isinstance(prompt, int) and isinstance(completion, int)
        usage = Usage(prompt_tokens=int(prompt or 0), completion_tokens=int(completion or 0))
        used_model = str(body.get("model") or model)
        return RawCompletion(
            text=content if isinstance(content, str) else None,
            model=used_model,
            usage=usage,
            # no usage block: the cost is unknown, not zero
            cost_usd=estimate_cost(model, usage) if reported else None,
        )
