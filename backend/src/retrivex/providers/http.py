"""POST-with-retry shared by the hosted embedders and the OpenAI-compatible LLM."""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from retrivex.providers.errors import ProviderError

Sleep = Callable[[float], Awaitable[None]]

DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_RETRIES = 3
DEFAULT_BACKOFF_SECONDS = 0.5
MAX_RETRY_AFTER_SECONDS = 30.0
RETRYABLE_STATUSES = frozenset({408, 409, 425, 429, 500, 502, 503, 504})


def _error_text(response: httpx.Response) -> str:
    """The provider's short error message when the body has one; never anything else."""
    try:
        body = response.json()
    except ValueError:
        return ""
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict) and isinstance(err.get("message"), str):
            return str(err["message"])[:200]
        if isinstance(body.get("message"), str):
            return str(body["message"])[:200]
    return ""


def _retry_delay(response: httpx.Response | None, attempt: int, backoff: float) -> float:
    delay = backoff * (2**attempt)
    if response is not None:
        header = response.headers.get("retry-after")
        if header is not None:
            with contextlib.suppress(ValueError):
                delay = max(delay, min(float(header), MAX_RETRY_AFTER_SECONDS))
    return delay


async def post_json(
    url: str,
    *,
    provider: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: float = DEFAULT_TIMEOUT_SECONDS,  # noqa: ASYNC109 - httpx client timeout
    retries: int = DEFAULT_RETRIES,
    backoff: float = DEFAULT_BACKOFF_SECONDS,
    sleep: Sleep = asyncio.sleep,
    batch_index: int | None = None,
) -> dict[str, Any]:
    """POST JSON, retrying 429/5xx/timeouts `retries` times with exponential backoff.

    Raises `ProviderError` (with `batch_index`) when the call still fails. The request body and the
    API key never appear in the error.
    """
    last_reason = "upstream_error"
    last_status: int | None = None
    last_message = "request failed"
    async with httpx.AsyncClient(timeout=timeout) as client:
        for attempt in range(retries + 1):
            response: httpx.Response | None = None
            try:
                response = await client.post(url, headers=headers, json=payload)
            except httpx.TimeoutException:
                last_reason, last_status, last_message = "timeout", None, "request timed out"
            except httpx.TransportError as exc:
                last_reason, last_status = "transport_error", None
                last_message = f"transport error ({type(exc).__name__})"
            else:
                status = response.status_code
                if status < 400:
                    try:
                        body = response.json()
                    except ValueError as exc:
                        raise ProviderError(
                            f"{provider} returned a non-JSON response",
                            provider=provider,
                            reason="invalid_response",
                            batch_index=batch_index,
                            upstream_status=status,
                        ) from exc
                    if not isinstance(body, dict):
                        raise ProviderError(
                            f"{provider} returned an unexpected response shape",
                            provider=provider,
                            reason="invalid_response",
                            batch_index=batch_index,
                            upstream_status=status,
                        )
                    return body
                detail = _error_text(response)
                last_status = status
                last_reason = "rate_limited" if status == 429 else "upstream_error"
                last_message = f"{provider} returned HTTP {status}" + (
                    f": {detail}" if detail else ""
                )
                if status not in RETRYABLE_STATUSES:
                    raise ProviderError(
                        last_message,
                        provider=provider,
                        reason=last_reason,
                        batch_index=batch_index,
                        upstream_status=status,
                    )
            if attempt < retries:
                await sleep(_retry_delay(response, attempt, backoff))
    raise ProviderError(
        f"{last_message} (after {retries + 1} attempts)",
        provider=provider,
        reason=last_reason,
        batch_index=batch_index,
        upstream_status=last_status,
    )
