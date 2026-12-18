"""Query endpoints under /api/v1/projects/{id}: retrieval, enriched retrieval (F-QRY-01/02)."""

import uuid

from fastapi import APIRouter, Depends, Request

from retrivex.auth.deps import CurrentUser, DbSession, current_user, owned_or_404
from retrivex.config import Settings
from retrivex.db.models.project import Project
from retrivex.providers.llm.base import LLM
from retrivex.ratelimit import limit_model_calls
from retrivex.retrieval.base import AugmentationResult, RetrievalFilters
from retrivex.schemas.query import (
    AugmentationOut,
    EmbeddingUsedOut,
    EnrichedQueryOut,
    IndexStats,
    QueryFilters,
    QueryMetrics,
    QueryOut,
    QueryRequest,
    QueryResultOut,
    ScoreStats,
    StageOut,
    TraceOut,
)
from retrivex.services import query_service
from retrivex.services.query_service import QueryOutcome, QueryParams

router = APIRouter(tags=["query"], dependencies=[Depends(current_user)])


def _filters(filters: QueryFilters | None) -> RetrievalFilters | None:
    if filters is None:
        return None
    return RetrievalFilters(
        document_ids=tuple(filters.document_ids) if filters.document_ids else None,
        file_type=filters.file_type,
        metadata=filters.metadata,
        date_after=filters.date_after,
        date_before=filters.date_before,
        min_chunk_size=filters.min_chunk_size,
    )


def _params(body: QueryRequest) -> QueryParams:
    return QueryParams(
        query=body.query,
        method=body.method,
        top_k=body.top_k,
        alpha=body.alpha,
        mmr_lambda=body.mmr_lambda,
        fetch_k=body.fetch_k,
        augmentation=body.augmentation,
        variants=body.variants,
        filters=_filters(body.filters),
        embedding_model=body.embedding_model,
        children=tuple(body.children) if body.children else None,
        window=body.window,
        parent_size=body.parent_size,
        rrf_k=body.rrf_k,
    )


def _augmentation_out(aug: AugmentationResult | None) -> AugmentationOut | None:
    if aug is None:
        return None
    return AugmentationOut(
        kind=aug.kind,
        status=aug.status,
        queries=list(aug.queries),
        error=aug.error,
        source=aug.source,
        provider=aug.provider,
        model=aug.model,
        cached=aug.cached,
        calls=aug.calls,
        prompt_tokens=aug.prompt_tokens,
        completion_tokens=aug.completion_tokens,
        cost_usd=aug.cost_usd,
        latency_ms=round(aug.latency_ms, 3),
        metadata=aug.metadata,
    )


def _out(outcome: QueryOutcome) -> QueryOut:
    result = outcome.result
    return QueryOut(
        project_id=outcome.project_id,
        query=outcome.query,
        method=outcome.method,
        status=result.status,
        notes=list(result.notes),
        legs=list(result.legs),
        embedding=EmbeddingUsedOut(
            model=outcome.embedding_model, provider=outcome.embedding_provider, dim=outcome.dim
        ),
        results=[
            QueryResultOut(
                chunk_id=c.chunk_id,
                document_id=c.document_id,
                filename=outcome.filenames.get(c.document_id, ""),
                text=c.text,
                start_char=c.start_char,
                end_char=c.end_char,
                metadata=c.metadata,
                score=c.score,
                scores=c.scores,
                rank=c.rank,
                stage=c.stage,
            )
            for c in result.chunks
        ],
        augmentation=_augmentation_out(outcome.augmentation),
        trace=TraceOut.model_validate(
            {
                **outcome.trace.as_dict(),
                "stages": [StageOut.model_validate(s.as_dict()) for s in outcome.trace.stages],
            }
        ),
    )


async def _run(
    request: Request, project: Project, body: QueryRequest, session: DbSession
) -> QueryOutcome:
    settings: Settings = request.app.state.settings
    llm: LLM | None = getattr(request.app.state, "llm", None)  # tests and embedders may inject one
    return await query_service.run_query(session, settings, project, _params(body), llm=llm)


@router.post(
    "/projects/{project_id}/query",
    response_model=QueryOut,
    dependencies=[Depends(limit_model_calls)],
)
async def query_project(
    project_id: uuid.UUID,
    body: QueryRequest,
    request: Request,
    user: CurrentUser,
    session: DbSession,
) -> QueryOut:
    """Scored chunks for a query (no generated answer). Every method comes from one registry; an
    unknown or unavailable one is 400 with `details.reason`."""
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    return _out(await _run(request, project, body, session))


@router.post(
    "/projects/{project_id}/query/enriched",
    response_model=EnrichedQueryOut,
    dependencies=[Depends(limit_model_calls)],
)
async def query_project_enriched(
    project_id: uuid.UUID,
    body: QueryRequest,
    request: Request,
    user: CurrentUser,
    session: DbSession,
) -> EnrichedQueryOut:
    """The query response plus timings, score statistics and index coverage. Same selection
    logic as `/query`: every method and augmentation is honoured."""
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    outcome = await _run(request, project, body, session)
    stats = query_service.score_stats([c.score for c in outcome.chunks])
    total, embedded, coverage, avg_chars = await query_service.index_stats(
        session, project.id, outcome.embedding_model
    )

    def ms(name: str) -> float:
        stage = outcome.trace.get(name)
        return round(stage.ms, 3) if stage is not None else 0.0

    metrics = QueryMetrics(
        embedding_ms=ms("embed"),
        augmentation_ms=ms("augment"),
        retrieval_ms=ms("retrieve"),
        total_ms=round(outcome.trace.total_ms, 3),
        scores=ScoreStats(**stats.__dict__),
        index=IndexStats(
            total_chunks=total,
            embedded_chunks=embedded,
            coverage_pct=round(coverage, 2),
            avg_chunk_chars=round(avg_chars, 2),
        ),
        comparison_hint=query_service.comparison_hint(stats, coverage, outcome.result.status),
    )
    base = _out(outcome)
    return EnrichedQueryOut(**base.model_dump(), metrics=metrics)
