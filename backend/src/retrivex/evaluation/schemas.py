"""The result of one metric. There is no silent 0.0: a metric that could not be computed says so."""

from typing import Any, Literal, Self

from pydantic import BaseModel, Field, model_validator

MetricStatus = Literal["ok", "skipped", "error"]


class MetricResult(BaseModel):
    """`ok` has a `value`; `skipped` (inputs missing, nothing to evaluate) and `error` (the
    computation failed) have `value=None` and a `reason`. `details` holds the inputs' sizes, the
    `provider` that scored it and similar facts; it never holds document text."""

    name: str
    value: float | None
    status: MetricStatus
    reason: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.status == "ok":
            if self.value is None:
                raise ValueError("an ok metric needs a value")
        elif self.value is not None or not self.reason:
            raise ValueError("a skipped or errored metric has no value and needs a reason")
        return self


def ok(name: str, value: float, **details: Any) -> MetricResult:
    return MetricResult(name=name, value=round(value, 4), status="ok", details=details)


def skipped(name: str, reason: str, **details: Any) -> MetricResult:
    return MetricResult(name=name, value=None, status="skipped", reason=reason, details=details)


def errored(name: str, reason: str, **details: Any) -> MetricResult:
    return MetricResult(name=name, value=None, status="error", reason=reason, details=details)
