"""Query endpoints under /api/v1/projects/{id}: retrieval, enriched retrieval (F-QRY-01/02)."""

import uuid

from fastapi import APIRouter, Depends, Request

from retrivex.auth.deps import CurrentUser, DbSession, current_user, owned_or_404
from retrivex.config import Settings
from retrivex.db.models.project import Project
from retrivex.providers.llm.base import LLM
from retrivex.ratelimit import limit_model_calls
from retrivex.retrieval.base import AugmentationResult, RetrievalFilters, RetrievedChunk
from retrivex.schemas.pipeline_test import (
    AnswerOut,
    ChunkJudgeOut,
    ChunkJudgeRequest,
    CitationOut,
    JudgeOut,
    PipelineRerankOut,
    PipelineRetrievalOut,
    PipelineTestOut,
    PipelineTestRequest,
)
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
    RerankInfoOut,
    ScoreStats,
    StageOut,
    TraceOut,
)
from retrivex.services import pipeline_test, query_service
from retrivex.services.pipeline_test import GenerationParams, PipelineOutcome, PipelineParams
from retrivex.services.query_service import QueryOutcome, QueryParams, RerankParams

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


def query_params(body: QueryRequest) -> QueryParams:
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
        rerank=(
            RerankParams(
                method=body.rerank.method,
                model=body.rerank.model,
                parameters=body.rerank.parameters,
                top_k=body.rerank.top_k,
            )
            if body.rerank
            else None
        ),
    )


def augmentation_out(aug: AugmentationResult | None) -> AugmentationOut | None:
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


def result_outs(outcome: QueryOutcome, chunks: list[RetrievedChunk]) -> list[QueryResultOut]:
    return [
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
        for c in chunks
    ]


def rerank_out(outcome: QueryOutcome) -> RerankInfoOut | None:
    rr = outcome.rerank
    if rr is None or outcome.rerank_method is None:
        return None
    return RerankInfoOut(
        method=outcome.rerank_method,
        implementation=rr.implementation,
        status=rr.status,
        error=rr.error,
        score_kind=rr.score_kind,
        provider=rr.provider,
        model=rr.model,
        candidates=len(outcome.candidates),
        notes=list(rr.notes),
    )


def query_out(outcome: QueryOutcome) -> QueryOut:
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
        results=result_outs(outcome, outcome.chunks),
        augmentation=augmentation_out(outcome.augmentation),
        rerank=rerank_out(outcome),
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
    return await query_service.run_query(session, settings, project, query_params(body), llm=llm)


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
    return query_out(await _run(request, project, body, session))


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
    base = query_out(outcome)
    return EnrichedQueryOut(**base.model_dump(), metrics=metrics)


# --- pipeline test and chunk judge (F-QRY-03, F-EVL-11, F-PRJ-05) ---------------------------------


def _pipeline_params(body: PipelineTestRequest) -> PipelineParams:
    cfg = body.config
    r, rr, g = cfg.retrieval, cfg.rerank, cfg.generation
    rerank = (
        RerankParams(method=rr.method, model=rr.model, parameters=rr.parameters, top_k=rr.top_k)
        if rr.method
        else None
    )
    query = QueryParams(
        query=body.query,
        method=r.method,
        top_k=pipeline_test.default_top_k(r.top_k, rr.top_k if rerank else None),
        alpha=r.alpha,
        mmr_lambda=r.mmr_lambda,
        fetch_k=r.fetch_k,
        augmentation=r.augmentation,
        variants=r.variants,
        filters=_filters(r.filters),
        embedding_model=r.embedding_model,
        children=tuple(r.children) if r.children else None,
        window=r.window,
        parent_size=r.parent_size,
        rrf_k=r.rrf_k,
        rerank=rerank,
    )
    generation = GenerationParams(
        model=g.model,
        temperature=g.temperature,
        max_tokens=g.max_tokens,
        context_chunks=g.context_chunks,
        context_chars=g.context_chars,
    )
    return PipelineParams(query=query, generation=generation, judge=cfg.judge)


def _pipeline_out(outcome: PipelineOutcome) -> PipelineTestOut:
    q = outcome.query
    ans, jd = outcome.answer, outcome.judge
    by_id = {c.chunk_id: c for c in outcome.context}
    scores = jd.scores
    rerank_info = rerank_out(q)
    return PipelineTestOut(
        project_id=q.project_id,
        query=q.query,
        status="ok" if outcome.status == "ok" else "partial",
        notes=outcome.notes,
        retrieval=PipelineRetrievalOut(
            method=q.method,
            status=q.result.status,
            notes=list(q.result.notes),
            legs=list(q.result.legs),
            embedding=EmbeddingUsedOut(
                model=q.embedding_model, provider=q.embedding_provider, dim=q.dim
            ),
            augmentation=augmentation_out(q.augmentation),
            results=result_outs(q, q.candidates),
        ),
        rerank=(
            PipelineRerankOut(info=rerank_info, results=result_outs(q, q.chunks))
            if rerank_info is not None
            else None
        ),
        context_chunk_ids=[c.chunk_id for c in outcome.context],
        answer=AnswerOut(
            status=ans.status,
            text=ans.text,
            citations=[
                CitationOut(
                    index=c.index,
                    chunk_id=c.chunk_id,
                    document_id=c.document_id,
                    filename=q.filenames.get(by_id[c.chunk_id].document_id, ""),
                )
                for c in ans.citations
            ],
            invalid_citations=ans.invalid_citations,
            context_count=ans.context_count,
            provider=ans.provider,
            model=ans.model,
            error=ans.error,
            notes=ans.notes,
            prompt_tokens=ans.prompt_tokens,
            completion_tokens=ans.completion_tokens,
            cost_usd=ans.cost_usd,
            latency_ms=round(ans.latency_ms, 3),
        ),
        judge=JudgeOut(
            status=jd.status,
            relevance=scores.relevance if scores else None,
            faithfulness=scores.faithfulness if scores else None,
            completeness=scores.completeness if scores else None,
            verdict=scores.verdict if scores else None,
            reasoning=scores.reasoning if scores else None,
            error=jd.error,
            provider=jd.provider,
            model=jd.model,
            prompt_tokens=jd.prompt_tokens,
            completion_tokens=jd.completion_tokens,
            cost_usd=jd.cost_usd,
        ),
        index=IndexStats(
            total_chunks=outcome.index[0],
            embedded_chunks=outcome.index[1],
            coverage_pct=round(outcome.index[2], 2),
            avg_chunk_chars=round(outcome.index[3], 2),
        ),
        trace=TraceOut.model_validate(
            {
                **q.trace.as_dict(),
                "stages": [StageOut.model_validate(s.as_dict()) for s in q.trace.stages],
            }
        ),
        total_cost_usd=q.trace.cost_usd,
    )


@router.post(
    "/projects/{project_id}/pipeline-test",
    response_model=PipelineTestOut,
    dependencies=[Depends(limit_model_calls)],
)
async def pipeline_test_project(
    project_id: uuid.UUID,
    body: PipelineTestRequest,
    request: Request,
    user: CurrentUser,
    session: DbSession,
) -> PipelineTestOut:
    """Retrieve, rerank (when configured), generate a cited answer and judge it, with the trace and
    total cost. Config keys may be camelCase or snake_case. A failed answer is reported as
    `answer.status="failed"` and is not judged; a judge reply that stays invalid after one retry is
    `judge.status="judge_failed"` (no verdict)."""
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    settings: Settings = request.app.state.settings
    llm: LLM | None = getattr(request.app.state, "llm", None)
    outcome = await pipeline_test.run_pipeline_test(
        session, settings, project, _pipeline_params(body), llm=llm
    )
    return _pipeline_out(outcome)


@router.post(
    "/projects/{project_id}/chunk-judge",
    response_model=ChunkJudgeOut,
    dependencies=[Depends(limit_model_calls)],
)
async def chunk_judge_project(
    project_id: uuid.UUID,
    body: ChunkJudgeRequest,
    request: Request,
    user: CurrentUser,
    session: DbSession,
) -> ChunkJudgeOut:
    """Grade chunks (ids of this project, or `{text, score}` objects) against a query with the
    language model. The chunk text is sent as delimited data. No chunks, malformed chunks or a
    model failure are 400."""
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    settings: Settings = request.app.state.settings
    llm: LLM | None = getattr(request.app.state, "llm", None)
    judgement, count = await pipeline_test.run_chunk_judge(
        session,
        settings,
        project,
        query=body.query,
        chunk_ids=body.chunk_ids,
        chunks=body.chunks,
        model=body.model,
        llm=llm,
    )
    return ChunkJudgeOut(
        status=judgement.status,
        evaluation=judgement.evaluation,
        chunk_count=count,
        provider=judgement.provider,
        model=judgement.model,
        prompt_tokens=judgement.prompt_tokens,
        completion_tokens=judgement.completion_tokens,
        cost_usd=judgement.cost_usd,
    )
