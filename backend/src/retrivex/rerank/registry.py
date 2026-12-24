"""One registry of rerank methods: names, aliases, defaults, availability and the factory.

`build(method, model, parameters, ctx)` validates `parameters` against a per-method schema
(`extra="forbid"`: unknown keys, including `provider` and `model` which would collide with the
factory arguments, are 400) and returns a `Reranker`. Unknown names are 400 `unknown_method`;
`cohere` and `llm_pairwise` are listed as `deferred` (a later phase) and are refused with
`reranker_unavailable`; nothing falls back to another method.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from retrivex.clip import clipped
from retrivex.config import Settings
from retrivex.providers.allowlist import check_embedding_model, check_llm_model
from retrivex.providers.embeddings.base import Embedder, get_embedder
from retrivex.providers.embeddings.local import sentence_transformers_installed
from retrivex.providers.errors import ProviderUnavailable
from retrivex.providers.llm.base import LLM, get_llm
from retrivex.rerank.base import (
    Reranker,
    RerankerInvalid,
    RerankerUnavailable,
)
from retrivex.rerank.bm25 import K1, B, BM25Reranker
from retrivex.rerank.cascade import CascadeReranker, CascadeStage
from retrivex.rerank.cross_encoder import (
    BGE_MODEL,
    DEFAULT_MODEL,
    KNOWN_MODELS,
    CrossEncoderReranker,
)
from retrivex.rerank.llm import (
    DEFAULT_CONCURRENCY,
    DEFAULT_STEP,
    DEFAULT_WINDOW,
    LLMListwiseReranker,
    LLMPointwiseReranker,
)
from retrivex.rerank.simple import (
    DEFAULT_CONTEXT_KEYS,
    DEFAULT_MMR_LAMBDA,
    ContextualReranker,
    DiversityReranker,
    LostInMiddleReranker,
    RRFReranker,
)
from retrivex.retrieval.base import RRF_K

DEFAULT_METHOD = "bm25"
MAX_DEPTH = 3  # nesting of contextual / lost_in_middle / cascade specs
MAX_STAGES = 6
MAX_KEEP = 200
FORBIDDEN_KEYS = ("provider", "model")  # would collide with the factory arguments (F-RRK-01)

Status = Literal["available", "unavailable", "deferred"]


@dataclass(frozen=True)
class BuildContext:
    """What the factory may need. Both are created only when a method asks for them."""

    settings: Settings
    llm: LLM | None = None
    embedder_factory: Callable[[str], Embedder] | None = None

    def get_llm(self) -> LLM:
        return self.llm if self.llm is not None else get_llm(self.settings)

    def get_embedder(self, model_id: str | None) -> Embedder:
        name = model_id or self.settings.default_embedding_model
        if self.embedder_factory is not None:
            return self.embedder_factory(name)
        check_embedding_model(self.settings, name)
        return get_embedder(name, self.settings)


# --- parameter schemas -----------------------------------------------------------------------


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoParams(_Params):
    pass


class RrfParams(_Params):
    k: int = Field(default=RRF_K, ge=1, le=1000)


class Bm25Params(_Params):
    k1: float = Field(default=K1, gt=0, le=10)
    b: float = Field(default=B, ge=0, le=1)


class PointwiseParams(_Params):
    concurrency: int = Field(default=DEFAULT_CONCURRENCY, ge=1, le=20)


class ListwiseParams(_Params):
    window_size: int = Field(default=DEFAULT_WINDOW, ge=2, le=50)
    step_size: int = Field(default=DEFAULT_STEP, ge=1, le=50)


class NestedSpec(_Params):
    """A reranker named inside another one's parameters."""

    method: str = Field(min_length=1, max_length=40)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    parameters: dict[str, Any] = Field(default_factory=dict)


def _nested(value: object) -> object:
    return {"method": value} if isinstance(value, str) else value


class LostInMiddleParams(_Params):
    pre_reranker: NestedSpec | None = None

    _coerce = field_validator("pre_reranker", mode="before")(_nested)


class DiversityParams(_Params):
    lambda_param: float = Field(default=DEFAULT_MMR_LAMBDA)
    embedding_model: str | None = Field(default=None, min_length=1, max_length=100)


class ContextualParams(_Params):
    base: NestedSpec | None = None
    metadata_keys: list[str] = Field(
        default_factory=lambda: list(DEFAULT_CONTEXT_KEYS), max_length=20
    )

    _coerce = field_validator("base", mode="before")(_nested)


class StageParams(_Params):
    method: str = Field(min_length=1, max_length=40)
    keep: int = Field(ge=1, le=MAX_KEEP)
    model: str | None = Field(default=None, min_length=1, max_length=200)
    parameters: dict[str, Any] = Field(default_factory=dict)


DEFAULT_CASCADE: tuple[dict[str, Any], ...] = (
    {"method": "bm25", "keep": 20},
    {"method": "llm_pointwise", "keep": 5},
)


class CascadeParams(_Params):
    stages: list[StageParams] | None = Field(default=None, min_length=1, max_length=MAX_STAGES)


# --- the registry ----------------------------------------------------------------------------


@dataclass(frozen=True)
class MethodInfo:
    name: str
    label: str
    description: str
    implementation: str
    score_kind: str
    default_model: str | None
    params: type[_Params]
    aliases: tuple[str, ...] = ()
    needs: str | None = None  # "llm", "embedder" or "local" (informational)
    deferred: str | None = None  # why the method is not built yet


_METHODS: tuple[MethodInfo, ...] = (
    MethodInfo(
        "bm25",
        "BM25",
        "Lexical BM25 over the candidate list; no model.",
        "bm25",
        "lexical",
        None,
        Bm25Params,
    ),
    MethodInfo(
        "flashrank",
        "FlashRank",
        "Alias reported as BM25: the FlashRank neural model is not "
        "installed, so the BM25 scorer runs (implementation 'bm25').",
        "bm25",
        "lexical",
        None,
        Bm25Params,
    ),
    MethodInfo(
        "rrf",
        "Reciprocal rank fusion",
        "Position-based score 1 / (k + position); input scores are ignored.",
        "rrf",
        "rank_fusion",
        None,
        RrfParams,
    ),
    MethodInfo(
        "cross_encoder",
        "Cross-encoder",
        "Local sentence-transformers cross-encoder; needs the "
        "`local` extra. `model` can be one of the known models or any Hugging Face cross-encoder.",
        "cross_encoder",
        "model",
        DEFAULT_MODEL,
        NoParams,
        aliases=("cross-encoder",),
        needs="local",
    ),
    MethodInfo(
        "bge",
        "BGE reranker",
        "The cross-encoder with BAAI/bge-reranker-base; needs the `local` extra.",
        "cross_encoder",
        "model",
        BGE_MODEL,
        NoParams,
        needs="local",
    ),
    MethodInfo(
        "llm_pointwise",
        "LLM pointwise",
        "One 0-10 grade per document from the language model "
        "(bounded concurrency). A document that could not be graded is unscored, not 0.",
        "llm_pointwise",
        "llm_grade",
        None,
        PointwiseParams,
        aliases=("llm",),
        needs="llm",
    ),
    MethodInfo(
        "llm_listwise",
        "LLM listwise",
        "The language model orders windows of passages (window "
        "10, step 5, from the end of the list). Scores are positional.",
        "llm_listwise",
        "positional",
        None,
        ListwiseParams,
        aliases=("listwise-llm", "listwise_llm"),
        needs="llm",
    ),
    MethodInfo(
        "lost_in_middle",
        "Lost in the middle",
        "Reorders so the strongest items sit at the start and end; optional `pre_reranker`.",
        "lost_in_middle",
        "none",
        None,
        LostInMiddleParams,
        aliases=("lost-in-middle",),
    ),
    MethodInfo(
        "diversity",
        "Diversity (MMR)",
        "Maximal marginal relevance over embeddings (lambda 0.7). `rerank` is the raw relevance.",
        "diversity",
        "relevance",
        None,
        DiversityParams,
        needs="embedder",
    ),
    MethodInfo(
        "contextual",
        "Contextual wrapper",
        "Prefixes source, title, section, page, author and "
        "date to each text before the base reranker (default bm25).",
        "contextual",
        "lexical",
        None,
        ContextualParams,
    ),
    MethodInfo(
        "cascade",
        "Cascade",
        "Stages that each keep N documents; default bm25 keep 20, then "
        "llm_pointwise keep 5. A failing stage is recorded as skipped.",
        "cascade",
        "llm_grade",
        None,
        CascadeParams,
        needs="llm",
    ),
    MethodInfo(
        "cohere",
        "Cohere rerank",
        "Hosted Cohere rerank API.",
        "cohere",
        "model",
        "rerank-english-v3.0",
        NoParams,
        deferred="Cohere rerank (F-RRK-04) is not built yet",
    ),
    MethodInfo(
        "llm_pairwise",
        "LLM pairwise",
        "Pairwise LLM comparisons.",
        "llm_pairwise",
        "positional",
        None,
        NoParams,
        aliases=("pairwise-llm", "pairwise_llm"),
        deferred="Pairwise LLM reranking (F-RRK-09) is not built yet",
    ),
)
_BY_NAME = {m.name: m for m in _METHODS}
_ALIASES = {alias: m.name for m in _METHODS for alias in m.aliases}


def normalize(name: str) -> str:
    key = name.strip().lower().replace(" ", "_")
    if key in _BY_NAME:
        return key
    return _ALIASES.get(key, _ALIASES.get(key.replace("_", "-"), key.replace("-", "_")))


def get_info(name: str) -> MethodInfo:
    info = _BY_NAME.get(normalize(name))
    if info is None:
        raise RerankerInvalid(
            "unknown_method",
            f"Unknown rerank method '{name[:60]}'",
            method=name[:60],
            known=[m.name for m in _METHODS],
        )
    return info


def status_of(info: MethodInfo) -> tuple[Status, str | None]:
    if info.deferred is not None:
        return "deferred", info.deferred
    if info.needs == "local" and not sentence_transformers_installed():
        return "unavailable", "needs the `local` extra (uv sync --extra local)"
    return "available", None


def list_methods() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for info in _METHODS:
        status, reason = status_of(info)
        schema = info.params.model_json_schema().get("properties", {})
        out.append(
            {
                "name": info.name,
                "label": info.label,
                "description": info.description,
                "aliases": list(info.aliases),
                "status": status,
                "available": status == "available",
                "reason": reason,
                "implementation": info.implementation,
                "score_kind": info.score_kind,
                "default_model": info.default_model,
                "needs": info.needs,
                "models": list(KNOWN_MODELS) if info.name == "cross_encoder" else [],
                "parameters": {
                    key: {"type": prop.get("type"), "default": prop.get("default")}
                    for key, prop in schema.items()
                },
            }
        )
    return out


def available_names() -> list[str]:
    return [m.name for m in _METHODS if status_of(m)[0] == "available"]


def _validate[P: _Params](model: type[P], parameters: dict[str, Any], method: str) -> P:
    for key in FORBIDDEN_KEYS:
        if key in parameters:
            raise RerankerInvalid(
                "invalid_parameters",
                f"parameters cannot contain '{key}': use the top-level '{key}' field",
                method=method,
                key=key,
            )
    try:
        return model.model_validate(parameters)
    except ValidationError as exc:
        errors = [
            {"loc": [clipped(str(p)) for p in e["loc"]], "type": e["type"]}
            for e in exc.errors()[:10]
        ]
        raise RerankerInvalid(
            "invalid_parameters",
            f"Invalid parameters for '{method}'",
            method=method,
            errors=errors,
        ) from exc


def build(
    method: str,
    model: str | None,
    parameters: dict[str, Any] | None,
    ctx: BuildContext,
    *,
    depth: int = 0,
) -> Reranker:
    """The reranker for `method`. Raises `RerankerInvalid` (400), `RerankerUnavailable` (400) or the
    provider's `ProviderUnavailable` (no LLM or embedding key)."""
    if depth > MAX_DEPTH:
        raise RerankerInvalid("invalid_parameters", f"Rerankers are nested deeper than {MAX_DEPTH}")
    info = get_info(method)
    params = _validate(info.params, dict(parameters or {}), info.name)
    status, reason = status_of(info)
    if status == "deferred":
        raise RerankerUnavailable(reason or "not built", cause="deferred", method=info.name)
    if model is not None and info.name not in (
        "cross_encoder",
        "bge",
        "llm_pointwise",
        "llm_listwise",
    ):
        raise RerankerInvalid(
            "invalid_parameters", f"'{info.name}' does not take a model", method=info.name
        )
    name = info.name
    if name in ("llm_pointwise", "llm_listwise") and ctx.llm is None:
        check_llm_model(ctx.settings, model)
    if name in ("bm25", "flashrank"):
        assert isinstance(params, Bm25Params)
        return BM25Reranker(name=name, k1=params.k1, b=params.b)
    if name == "rrf":
        assert isinstance(params, RrfParams)
        return RRFReranker(params.k)
    if name in ("cross_encoder", "bge"):
        return CrossEncoderReranker(model, name=name)
    if name == "llm_pointwise":
        assert isinstance(params, PointwiseParams)
        return LLMPointwiseReranker(ctx.get_llm(), model=model, concurrency=params.concurrency)
    if name == "llm_listwise":
        assert isinstance(params, ListwiseParams)
        if params.step_size > params.window_size:
            raise RerankerInvalid(
                "invalid_parameters", "step_size cannot be larger than window_size", method=name
            )
        return LLMListwiseReranker(
            ctx.get_llm(), model=model, window_size=params.window_size, step_size=params.step_size
        )
    if name == "lost_in_middle":
        assert isinstance(params, LostInMiddleParams)
        pre = params.pre_reranker
        return LostInMiddleReranker(
            build(pre.method, pre.model, pre.parameters, ctx, depth=depth + 1) if pre else None
        )
    if name == "diversity":
        assert isinstance(params, DiversityParams)
        if not 0.0 <= params.lambda_param <= 1.0:
            raise RerankerInvalid(
                "invalid_parameters", "lambda_param must be between 0 and 1", method=name
            )
        return DiversityReranker(ctx.get_embedder(params.embedding_model), params.lambda_param)
    if name == "contextual":
        assert isinstance(params, ContextualParams)
        base = params.base or NestedSpec(method=DEFAULT_METHOD)
        return ContextualReranker(
            build(base.method, base.model, base.parameters, ctx, depth=depth + 1),
            params.metadata_keys,
        )
    if name == "cascade":
        assert isinstance(params, CascadeParams)
        specs = params.stages or [StageParams.model_validate(s) for s in DEFAULT_CASCADE]
        return CascadeReranker([_stage(spec, ctx, depth) for spec in specs])
    raise RerankerInvalid("unknown_method", f"Unknown rerank method '{name}'")  # pragma: no cover


def _stage(spec: StageParams, ctx: BuildContext, depth: int) -> CascadeStage:
    """A stage that cannot be built (missing extra, key, LLM) is kept and reported as skipped when
    the cascade runs; an invalid stage is a 400 now."""
    if normalize(spec.method) == "cascade":
        raise RerankerInvalid("invalid_parameters", "A cascade stage cannot be a cascade")
    name = get_info(spec.method).name
    try:
        reranker = build(spec.method, spec.model, spec.parameters, ctx, depth=depth + 1)
    except RerankerUnavailable as exc:
        return CascadeStage(name, spec.keep, None, f"{exc.reason}: {exc.message}")
    except ProviderUnavailable as exc:
        return CascadeStage(name, spec.keep, None, f"{exc.reason}: {exc.message}")
    return CascadeStage(name, spec.keep, reranker)
