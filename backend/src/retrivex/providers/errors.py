"""Typed provider errors. Both render through the standard error envelope (`AppError`)."""

from typing import Any

from retrivex.errors import AppError, ErrorCode

# Reasons a model or provider cannot be used (the `details.reason` of `ProviderUnavailable`).
REASON_MISSING_KEY = "missing_api_key"
REASON_NOT_INSTALLED = "not_installed"
REASON_UNSUPPORTED = "unsupported"
REASON_UNKNOWN_MODEL = "unknown_model"
REASON_NOT_CONFIGURED = "not_configured"


class ProviderUnavailable(AppError):
    """The requested provider or model cannot be used here (no key, extra not installed, ...).

    There is never a silent fallback to another provider: callers see this error.
    """

    def __init__(self, message: str, *, reason: str, model: str | None = None) -> None:
        details: dict[str, Any] = {"reason": reason}
        if model is not None:
            details["model"] = model
        super().__init__(
            ErrorCode.EXTERNAL_SERVICE_ERROR, message, details=details, status_code=503
        )
        self.reason = reason
        self.model = model


class ProviderError(AppError):
    """A provider call failed (after retries). Carries the failing batch index when batched."""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        reason: str = "upstream_error",
        batch_index: int | None = None,
        upstream_status: int | None = None,
    ) -> None:
        details: dict[str, Any] = {"provider": provider, "reason": reason}
        if batch_index is not None:
            details["batch_index"] = batch_index
        if upstream_status is not None:
            details["upstream_status"] = upstream_status
        super().__init__(ErrorCode.EXTERNAL_SERVICE_ERROR, message, details=details)
        self.provider = provider
        self.reason = reason
        self.batch_index = batch_index
        self.upstream_status = upstream_status


class EmptyReplyError(ProviderError):
    """The model returned no text (a null or blank reply). Never passed on as a null."""

    def __init__(self, *, provider: str) -> None:
        super().__init__(
            "The model returned an empty reply", provider=provider, reason="empty_reply"
        )
