"""Run a query against a project: resolve the embedding model, embed the query, augment, retrieve
and trace (F-QRY-01, F-QRY-02, X-TRC-01).

One selection path serves both query endpoints (spec: the retriever was chosen in three places with
different fallbacks). Retrieval itself is `retrivex.retrieval`; this module adds the database
backend, the providers and the trace. Nothing here logs the query or the chunk text.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.config import Settings
from retrivex.db.models.document import Document
from retrivex.db.models.project import Project
from retrivex.errors import AppError, ErrorCode
from retrivex.providers.allowlist import check_embedding_model
from retrivex.providers.embeddings import catalogue
from retrivex.providers.embeddings.base import Embedder, get_embedder
from retrivex.providers.errors import ProviderError
from retrivex.providers.llm.base import LLM, get_llm
from retrivex.providers.metering import is_paid
from retrivex.rerank import registry as rerank_registry
from retrivex.rerank.base import RerankResult
from retrivex.retrieval import registry
from retrivex.retrieval.augment import AUGMENTED_STRATEGIES, Augmenter, TTLCache, run_augmented
from retrivex.retrieval.base import (
    AugmentationKind,
    AugmentationResult,
    EmbedFailure,
    RetrievalError,
    RetrievalFilters,
    RetrievalRequest,
    RetrievalResult,
    RetrievedChunk,
)
from retrivex.retrieval.pg_backend import PgSearchBackend
from retrivex.retrieval.trace import Trace
from retrivex.services import chunking_service, embedding_service

APPROX_CHARS_PER_TOKEN = 4


@dataclass(frozen=True)
class RerankParams:
    """A reranker to run on the retrieved candidates (`top_k` is the number kept, `candidates`
    how many of the first retrieved it ranks: None is all of them)."""

    method: str
    model: str | None = None
    parameters: dict[str, Any] = field(default_factory=dict)
    top_k: int = 5
    candidates: int | None = None


@dataclass(frozen=True)
class QueryParams:
    query: str
    method: str = "hybrid"
    top_k: int = 5
    alpha: float = 0.7
    mmr_lambda: float = 0.5
    fetch_k: int = 20
    augmentation: AugmentationKind | None = None
    variants: int = 3
    filters: RetrievalFilters | None = None
    embedding_model: str | None = None
    children: tuple[str, ...] | None = None
    window: int = 3
    parent_size: int = 2000
    rrf_k: int = 60
    rerank: RerankParams | None = None


@dataclass
class QueryOutcome:
    project_id: uuid.UUID
    query: str
    method: str
    result: RetrievalResult
    trace: Trace
    augmentation: AugmentationResult | None
    embedding_model: str
    embedding_provider: str
    dim: int
    filenames: dict[uuid.UUID, str] = field(default_factory=dict)
    rerank: RerankResult | None = None
    rerank_method: str | None = None

    @property
    def candidates(self) -> list[RetrievedChunk]:
        """What retrieval returned, before any reranking."""
        return self.result.chunks

    @property
    def chunks(self) -> list[RetrievedChunk]:
        """The final ranking: the reranked chunks when a reranker ran, else the retrieved ones."""
        return self.rerank.items if self.rerank is not None else self.result.chunks


def _tokens(texts: Sequence[str]) -> int:
    return sum(math.ceil(len(t) / APPROX_CHARS_PER_TOKEN) for t in texts)


def resolve_model(project: Project, requested: str | None, settings: Settings) -> tuple[str, int]:
    """(model id, dimension) of the embedding model to query with; 400 when it is not in the
    catalogue."""
    model_id = chunking_service.resolve_embedding_model(project, requested, settings)
    spec = catalogue.find_spec(catalogue.MODEL_ALIASES.get(model_id, model_id))
    if spec is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"Unknown embedding model '{model_id}'",
            details={"resource": "embedding_model", "id": model_id},
        )
    check_embedding_model(settings, spec.id)
    return spec.id, spec.dimensions


def plan_method(
    method: str, augmentation: AugmentationKind | None
) -> tuple[str, AugmentationKind | None, str]:
    """(method name, augmentation kind, base strategy name).

    `hyde`, `multi_query` and `query_expansion` are strategies of their own (they wrap `hybrid`);
    any other method can be wrapped with `augmentation`. Both at once must agree.
    """
    info = registry.get_info(method)
    registry.get_strategy(info.name)  # unavailable -> 400 before any model call
    shorthand = AUGMENTED_STRATEGIES.get(info.name)
    if shorthand is not None:
        if augmentation is not None and augmentation != shorthand:
            raise RetrievalError(
                "conflicting_augmentation",
                f"method '{info.name}' already applies '{shorthand}'; "
                f"augmentation '{augmentation}' cannot be combined with it",
                method=info.name,
                augmentation=augmentation,
            )
        return info.name, shorthand, "hybrid"
    return info.name, augmentation, info.name


def _embed_function(embedder: Embedder, sent: list[str], session: AsyncSession) -> Any:
    """The embedder retrieval strategies call; `sent` collects what was embedded, to price it."""

    async def embed(texts: Sequence[str]) -> list[list[float]]:
        await session.commit()  # no connection is held while the model is waited for
        try:
            vectors = await embedder.embed_documents(list(texts))
        except ProviderError as exc:
            raise EmbedFailure(exc.reason) from exc
        sent.extend(texts)
        return vectors

    return embed


async def _filenames(session: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    rows = await session.execute(
        select(Document.id, Document.original_filename).where(Document.id.in_(ids))
    )
    return {row.id: row.original_filename for row in rows}


async def run_query(
    session: AsyncSession,
    settings: Settings,
    project: Project,
    params: QueryParams,
    *,
    llm: LLM | None = None,
    cache: TTLCache | None = None,
) -> QueryOutcome:
    """Run `params` against `project`. The caller has already checked that the user owns it.

    Raises `RetrievalError` (400) for an unknown or unavailable method or a bad parameter,
    `ProviderUnavailable` (503) when the embedding model or the LLM is not configured, and
    `ProviderError` (502) when the query itself cannot be embedded.
    """
    method, kind, base_name = plan_method(params.method, params.augmentation)
    base = registry.get_strategy(base_name)
    registry.get_strategy(method)
    model_id, dim = resolve_model(project, params.embedding_model, settings)
    embedder = get_embedder(model_id, settings)
    augmenter = Augmenter(llm or get_llm(settings), cache=cache) if kind is not None else None
    reranker = None
    if params.rerank is not None:  # built first so a bad method or parameters fail before any call
        reranker = rerank_registry.build(
            params.rerank.method,
            params.rerank.model,
            params.rerank.parameters,
            rerank_registry.BuildContext(settings=settings, llm=llm),
        )
    reranked: RerankResult | None = None

    # A pooled connection is held only while the database is read: every wait for a model below
    # starts after a commit. Callers have nothing uncommitted here.
    await session.commit()
    with Trace() as trace:
        with trace.stage("embed", target="query", dim=dim) as stage:
            vector = await embedder.embed_query(params.query)
            stage.model_call(
                provider=embedder.provider,
                model=embedder.model_id,
                tokens=_tokens([params.query]),
                cost_usd=_tokens([params.query]) * embedder.price_per_million_tokens / 1e6,
            )
            stage.detail["tokens_estimated"] = True

        augmentation: AugmentationResult | None = None
        if kind is not None and augmenter is not None:
            with trace.stage("augment", kind=kind) as stage:
                augmentation = await augmenter.generate(kind, params.query, params.variants)
                stage.model_call(
                    provider=augmentation.provider,
                    model=augmentation.model,
                    tokens=augmentation.prompt_tokens + augmentation.completion_tokens,
                    cost_usd=augmentation.cost_usd,
                )
                stage.detail.update(
                    status=augmentation.status,
                    cached=augmentation.cached,
                    queries=len(augmentation.queries),
                    calls=augmentation.calls,
                )
                if augmentation.status == "failed":
                    stage.status = "failed"
                    stage.detail["error"] = augmentation.error
        else:
            trace.skipped("augment", "no augmentation requested")

        retrieval_texts: list[str] = []
        request = RetrievalRequest(
            query=params.query,
            query_vector=vector,
            top_k=params.top_k,
            fetch_k=params.fetch_k,
            alpha=params.alpha,
            mmr_lambda=params.mmr_lambda,
            filters=params.filters,
            parent_size=params.parent_size,
            window=params.window,
            variants=params.variants,
            children=params.children,
            rrf_k=params.rrf_k,
            base_method=base_name,
            embed=_embed_function(embedder, retrieval_texts, session),
            augmenter=augmenter,
        )
        backend = PgSearchBackend(session, project.id, model_id, dim)
        with trace.stage("retrieve", strategy=method, backend="postgres") as stage:
            if kind is not None and augmentation is not None:
                result = await run_augmented(backend, request, augmentation, base, stage=method)
            else:
                result = await registry.get_strategy(method)(backend, request)
            if "vector" in result.legs:
                only = params.filters.document_ids if params.filters else None
                missing = await embedding_service.count_missing(session, project.id, model_id, only)
                if missing:  # a model change or an indexing run that did not finish
                    note = (
                        f"{missing} chunks have no vector of {model_id}, so vector search cannot "
                        "find them: chunk the project again"
                    )
                    result = replace(result, status="degraded", notes=(*result.notes, note))
            stage.detail.update(
                status=result.status,
                results=len(result.chunks),
                legs=list(result.legs),
                notes=list(result.notes),
            )
            if result.status == "degraded":
                stage.status = "degraded"
            # Sentences or query variants embedded by the strategy: left out, the total would
            # be a partial sum.
            if retrieval_texts and is_paid(embedder.provider):
                tokens = _tokens(retrieval_texts)
                stage.model_call(
                    provider=embedder.provider,
                    model=embedder.model_id,
                    tokens=tokens,
                    cost_usd=tokens * embedder.price_per_million_tokens / 1e6,
                )
                stage.detail["tokens_estimated"] = True

        if reranker is not None and params.rerank is not None:
            await session.commit()
            candidates = result.chunks[: params.rerank.candidates]
            with trace.stage(
                "rerank",
                method=rerank_registry.get_info(params.rerank.method).name,
                candidates=len(candidates),
                top_k=params.rerank.top_k,
            ) as stage:
                reranked = await reranker.rerank(params.query, candidates, params.rerank.top_k)
                usage = reranked.usage
                stage.model_call(
                    provider=reranked.provider,
                    model=reranked.model,
                    tokens=usage.prompt_tokens + usage.completion_tokens,
                    cost_usd=usage.cost_usd,
                )
                stage.detail.update(
                    status=reranked.status,
                    implementation=reranked.implementation,
                    score_kind=reranked.score_kind,
                    results=len(reranked.items),
                    calls=usage.calls,
                )
                if reranked.status != "ok":
                    stage.status = "degraded"
                    stage.detail["error"] = reranked.error

    names = await _filenames(
        session, {c.document_id for c in [*result.chunks, *(reranked.items if reranked else [])]}
    )
    return QueryOutcome(
        project_id=project.id,
        query=params.query,
        method=method,
        result=result,
        trace=trace,
        augmentation=augmentation,
        embedding_model=model_id,
        embedding_provider=embedder.provider,
        dim=dim,
        filenames=names,
        rerank=reranked,
        rerank_method=(
            rerank_registry.get_info(params.rerank.method).name if params.rerank else None
        ),
    )


# --- enrichment (F-QRY-02) ------------------------------------------------------------------------


@dataclass(frozen=True)
class ScoreStatsData:
    count: int
    max: float | None
    min: float | None
    mean: float | None
    spread: float | None
    top_gap: float | None


def score_stats(scores: Sequence[float]) -> ScoreStatsData:
    """max, min, mean, spread (max - min) and top gap (best minus second best) of the scores."""
    if not scores:
        return ScoreStatsData(0, None, None, None, None, None)
    ordered = sorted(scores, reverse=True)
    top, low = ordered[0], ordered[-1]
    return ScoreStatsData(
        count=len(ordered),
        max=top,
        min=low,
        mean=sum(ordered) / len(ordered),
        spread=top - low,
        top_gap=(top - ordered[1]) if len(ordered) > 1 else None,
    )


def comparison_hint(stats: ScoreStatsData, coverage_pct: float, status: str) -> str:
    """A short plain-text reading of the scores (no model involved)."""
    if stats.count == 0:
        if coverage_pct == 0.0:
            return "No results and no chunk has a vector for this model: embed the project first."
        return "No chunk matched the query with these settings."
    parts: list[str] = []
    if stats.top_gap is not None and stats.spread:
        share = stats.top_gap / stats.spread
        parts.append(
            "the best result stands clearly apart from the rest"
            if share >= 0.5
            else "the top results score close together"
        )
    elif stats.count == 1:
        parts.append("only one result was returned")
    if coverage_pct < 100.0:
        parts.append(f"only {coverage_pct:.0f}% of chunks have a vector for this model")
    if status == "degraded":
        parts.append("the search is degraded (see notes)")
    return ("Scores: " + "; ".join(parts) + ".") if parts else "Scores look healthy."


async def index_stats(
    session: AsyncSession, project_id: uuid.UUID, model_id: str
) -> tuple[int, int, float, float]:
    """(total chunks, chunks with a vector for `model_id`, coverage %, average chunk chars)."""
    total = await embedding_service.count_chunks(session, project_id)
    embedded = await embedding_service.count_embedded(session, project_id, model_id)
    avg = (
        await session.execute(
            text("SELECT coalesce(avg(char_length(text)), 0) FROM chunks WHERE project_id = :p"),
            {"p": project_id},
        )
    ).scalar_one()
    coverage = (embedded / total * 100.0) if total else 0.0
    return total, embedded, coverage, float(avg)
