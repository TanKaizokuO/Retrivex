"""Rerank request and response schemas (F-RRK-01)."""

import re
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_DOCUMENTS = 500
MAX_QUERY_CHARS = 2000
MAX_METADATA_DEPTH = 100
_LONE_SURROGATE = re.compile(r"[\ud800-\udfff]")


def _check_returnable(value: Any) -> None:
    """Refuse what a reply cannot carry back: a lone surrogate has no UTF-8 form, and the JSON
    encoder gives up on very deep nesting. Not recursive, as the input may be that deep."""
    stack: list[tuple[int, Any]] = [(0, value)]
    while stack:
        depth, item = stack.pop()
        if depth > MAX_METADATA_DEPTH:
            raise ValueError("nested too deeply")
        if isinstance(item, str):
            if _LONE_SURROGATE.search(item):
                raise ValueError("lone surrogates are not valid text")
        elif isinstance(item, dict):
            stack.extend((depth, key) for key in item)
            stack.extend((depth + 1, child) for child in item.values())
        elif isinstance(item, list):
            stack.extend((depth + 1, child) for child in item)


class RerankDocument(BaseModel):
    """A candidate. `text` is checked by the service so that a missing or blank text is a 400
    (spec F-RRK-01), not a 422."""

    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(default=None, max_length=200)
    text: str | None = None
    metadata: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _returnable(self) -> Self:
        _check_returnable(self.text)
        _check_returnable(self.metadata)
        return self


class RerankRequest(BaseModel):
    """Body of `POST /rerank`. `parameters` is validated per method (unknown keys, including
    `provider` and `model`, are 400); an unknown `method` is 400 `unknown_method`."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)
    documents: list[RerankDocument] = Field(max_length=MAX_DOCUMENTS)
    method: str = Field(default="bm25", min_length=1, max_length=40)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    top_k: int = Field(default=5, ge=1, le=100)
    parameters: dict[str, Any] = Field(default_factory=dict)


class RerankedDocument(BaseModel):
    index: int  # position in the request's `documents`
    id: str | None
    text: str
    metadata: dict[str, Any] | None
    rank: int
    score: float | None  # None when the document has no rerank score (see `scored`)
    scored: bool
    scores: dict[str, float]


class RerankStageOut(BaseModel):
    method: str
    keep: int
    status: Literal["ok", "partial", "degraded", "skipped"]
    implementation: str
    input_count: int
    output_count: int
    error: str | None


class RerankUsageOut(BaseModel):
    calls: int
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float | None


class RerankOut(BaseModel):
    method: str
    implementation: str  # what actually ran (flashrank -> bm25)
    status: Literal["ok", "partial", "degraded"]
    error: str | None
    score_kind: str
    provider: str
    model: str | None
    notes: list[str]
    results: list[RerankedDocument]
    stages: list[RerankStageOut]
    usage: RerankUsageOut
    latency_ms: float


class RerankMethodOut(BaseModel):
    name: str
    label: str
    description: str
    aliases: list[str]
    status: Literal["available", "unavailable", "deferred"]
    available: bool
    reason: str | None
    implementation: str
    score_kind: str
    default_model: str | None
    needs: str | None
    models: list[str]
    parameters: dict[str, Any]


class RerankMethodsOut(BaseModel):
    default_method: str
    methods: list[RerankMethodOut]
