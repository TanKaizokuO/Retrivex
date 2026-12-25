"""Rerank endpoints under /api/v1: the stateless rerank (F-RRK-01) and the method list."""

from fastapi import APIRouter, Depends, Request

from retrivex.auth.deps import CurrentUser, DbSession, current_user
from retrivex.config import Settings
from retrivex.providers.llm.base import LLM
from retrivex.ratelimit import charge_estimate, limit_model_calls
from retrivex.rerank import registry
from retrivex.schemas.rerank import (
    RerankedDocument,
    RerankMethodOut,
    RerankMethodsOut,
    RerankOut,
    RerankRequest,
    RerankStageOut,
    RerankUsageOut,
)
from retrivex.services import call_estimates, rerank_service
from retrivex.services.rerank_service import RerankOutcome

router = APIRouter(tags=["rerank"], dependencies=[Depends(current_user)])


def _out(body: RerankRequest, outcome: RerankOutcome) -> RerankOut:
    result = outcome.result
    unscored = result.unscored_ids
    results = []
    for item in result.items:
        index = outcome.positions[item.chunk_id]
        doc = body.documents[index]
        score = item.scores.get("rerank")
        results.append(
            RerankedDocument(
                index=index,
                id=doc.id,
                text=doc.text or "",
                metadata=doc.metadata,
                rank=item.rank,
                score=score,
                scored=score is not None and item.chunk_id not in unscored,
                scores=item.scores,
            )
        )
    return RerankOut(
        method=outcome.method,
        implementation=result.implementation,
        status=result.status,
        error=result.error,
        score_kind=result.score_kind,
        provider=result.provider,
        model=result.model,
        notes=list(result.notes),
        results=results,
        stages=[
            RerankStageOut(
                method=s.method,
                keep=s.keep,
                status=s.status,
                implementation=s.implementation,
                input_count=s.input_count,
                output_count=s.output_count,
                error=s.error,
            )
            for s in result.stages
        ],
        usage=RerankUsageOut(
            calls=result.usage.calls,
            prompt_tokens=result.usage.prompt_tokens,
            completion_tokens=result.usage.completion_tokens,
            cost_usd=result.usage.cost_usd,
        ),
        latency_ms=round(outcome.latency_ms, 3),
    )


@router.get("/rerank/methods", response_model=RerankMethodsOut)
async def rerank_methods() -> RerankMethodsOut:
    """Every rerank method with its status (`available`, `unavailable` or `deferred`), defaults and
    parameters."""
    return RerankMethodsOut(
        default_method=registry.DEFAULT_METHOD,
        methods=[RerankMethodOut.model_validate(m) for m in registry.list_methods()],
    )


@router.post("/rerank", response_model=RerankOut, dependencies=[Depends(limit_model_calls)])
async def rerank(
    body: RerankRequest, request: Request, user: CurrentUser, session: DbSession
) -> RerankOut:
    """Rerank caller-supplied documents. A method that cannot run here is 400
    `reranker_unavailable`; a model failure is 502 `reranker_failed`; partial results are labelled
    (`status`, `scored`). Nothing is ranked by invented scores."""
    settings: Settings = request.app.state.settings
    llm: LLM | None = getattr(request.app.state, "llm", None)  # tests may inject one
    calls = call_estimates.rerank_calls(
        settings, llm, body.method, body.model, body.parameters, len(body.documents)
    )
    await charge_estimate(request, user, calls)
    await session.close()  # no connection is held while the model is waited for
    outcome = await rerank_service.run_rerank(
        settings,
        query=body.query,
        documents=body.documents,
        method=body.method,
        model=body.model,
        top_k=body.top_k,
        parameters=body.parameters,
        llm=llm,
    )
    return _out(body, outcome)
