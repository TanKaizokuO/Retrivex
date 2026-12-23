"""One hook that every paid model request passes through, so it can be counted.

The request or job that runs sets the meter (a context variable); providers that cost money call
`charge_model_calls` before each request they send, retries included (`providers.http`). With no
meter (CLI, unit tests) nothing is counted.
"""

from collections.abc import Awaitable, Callable
from contextvars import ContextVar, Token

Charge = Callable[[int], Awaitable[None]]

FREE_PROVIDERS = frozenset({"fake", "retrivex", "local"})  # offline or on this machine

_meter: ContextVar[Charge | None] = ContextVar("model_call_meter", default=None)


def is_paid(provider: str) -> bool:
    return provider not in FREE_PROVIDERS


def set_meter(charge: Charge | None) -> Token[Charge | None]:
    return _meter.set(charge)


def reset_meter(token: Token[Charge | None]) -> None:
    _meter.reset(token)


async def charge_model_calls(calls: int = 1) -> None:
    """Count `calls` paid requests about to be made; raises when the allowance is used up."""
    charge = _meter.get()
    if charge is not None:
        await charge(calls)
