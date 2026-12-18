"""Per-stage tracing of a query (X-TRC-01).

`Trace` is a context manager that collects stages `{name, started, ms, provider, model, tokens,
cost_usd, status, detail}`. A stage that raises is recorded as `failed` and the exception goes on.
`detail` holds ids, counts and notes only: never document text, prompts or answers.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import TracebackType
from typing import Any, Literal

StageStatus = Literal["ok", "failed", "degraded", "skipped"]


@dataclass
class Stage:
    name: str
    started: str = ""
    ms: float = 0.0
    provider: str | None = None
    model: str | None = None
    tokens: int = 0
    cost_usd: float | None = 0.0
    status: StageStatus = "ok"
    detail: dict[str, Any] = field(default_factory=dict)

    def model_call(
        self,
        *,
        provider: str | None,
        model: str | None,
        tokens: int = 0,
        cost_usd: float | None = 0.0,
    ) -> None:
        """Record the provider call this stage made (accumulates tokens and cost)."""
        self.provider, self.model = provider, model
        self.tokens += tokens
        if cost_usd is None or self.cost_usd is None:
            self.cost_usd = None
        else:
            self.cost_usd += cost_usd

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "started": self.started,
            "ms": round(self.ms, 3),
            "provider": self.provider,
            "model": self.model,
            "tokens": self.tokens,
            "cost_usd": self.cost_usd,
            "status": self.status,
            "detail": self.detail,
        }


class Trace:
    """`with Trace() as trace:` then `with trace.stage("embed") as st: ...` per step."""

    def __init__(self) -> None:
        self.stages: list[Stage] = []
        self.total_ms = 0.0
        self._t0 = 0.0

    def __enter__(self) -> Trace:
        self._t0 = time.perf_counter()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.total_ms = (time.perf_counter() - self._t0) * 1000.0

    @contextmanager
    def stage(self, name: str, **detail: Any) -> Iterator[Stage]:
        stage = Stage(name=name, started=datetime.now(UTC).isoformat(), detail=dict(detail))
        self.stages.append(stage)
        t0 = time.perf_counter()
        try:
            yield stage
        except BaseException:
            stage.status = "failed"
            raise
        finally:
            stage.ms = (time.perf_counter() - t0) * 1000.0

    def skipped(self, name: str, reason: str) -> Stage:
        """Record a stage that did not run (for example augmentation when none was asked for)."""
        stage = Stage(
            name=name,
            started=datetime.now(UTC).isoformat(),
            status="skipped",
            detail={"reason": reason},
        )
        self.stages.append(stage)
        return stage

    def get(self, name: str) -> Stage | None:
        return next((s for s in self.stages if s.name == name), None)

    @property
    def cost_usd(self) -> float | None:
        """Total cost, or None when any stage's cost is unknown (never guessed)."""
        total = 0.0
        for stage in self.stages:
            if stage.cost_usd is None:
                return None
            total += stage.cost_usd
        return total

    @property
    def tokens(self) -> int:
        return sum(s.tokens for s in self.stages)

    def as_dict(self) -> dict[str, Any]:
        return {
            "total_ms": round(self.total_ms, 3),
            "tokens": self.tokens,
            "cost_usd": self.cost_usd,
            "stages": [s.as_dict() for s in self.stages],
        }
