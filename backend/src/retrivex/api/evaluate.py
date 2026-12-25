"""Stateless evaluation endpoints under /api/v1/evaluate (F-EVL-01 .. F-EVL-08).

Nothing is stored. A metric that cannot be computed is reported `skipped` or `error` per metric;
a model that is not configured is 503 before any call; `context_recall` requested without a ground
truth is 422.
"""

from fastapi import APIRouter, Depends, Request

from retrivex.auth.deps import CurrentUser, DbSession, current_user
from retrivex.config import Settings
from retrivex.db.models.user import User
from retrivex.evaluation.metrics import DEFAULT_TOP_K, METRICS
from retrivex.providers.allowlist import check_embedding_model, check_llm_model
from retrivex.providers.llm.base import LLM
from retrivex.ratelimit import charge_estimate, limit_model_calls
from retrivex.schemas.evaluate import (
    BatchOut,
    BatchRequest,
    EvaluateItem,
    MetricInfoOut,
    MetricsOut,
    QualityOut,
    QualityRequest,
    RunOut,
    RunRequest,
)
from retrivex.services import call_estimates, evaluation_service

router = APIRouter(prefix="/evaluate", tags=["evaluate"], dependencies=[Depends(current_user)])

LABEL_RULE = (
    "Relevance labels are booleans; an integer counts as true when greater than 0. A label "
    "metric needs every chunk labelled: otherwise it is reported as skipped (no chunk is "
    "coerced to false)."
)


def _llm(request: Request) -> LLM | None:
    return getattr(request.app.state, "llm", None)  # tests may inject one


async def _count_calls(
    request: Request,
    user: User,
    requested: list[str] | None,
    items: list[EvaluateItem],
    model: str | None,
    embedding_model: str | None,
) -> None:
    settings: Settings = request.app.state.settings
    names = evaluation_service.select_metrics(requested, items)
    if "answer_relevancy" in names:  # refused models are not counted
        check_embedding_model(settings, embedding_model)
    if _llm(request) is None:
        check_llm_model(settings, model)
    calls = call_estimates.metric_calls(settings, _llm(request), names, items, embedding_model)
    await charge_estimate(request, user, calls)


@router.get("/metrics", response_model=MetricsOut)
async def list_metrics() -> MetricsOut:
    """The metric catalogue with what each metric needs."""
    return MetricsOut(
        metrics=[
            MetricInfoOut(
                name=m.name,
                description=m.description,
                value_range=m.value_range,
                needs_labels=m.needs_labels,
                needs_ground_truth=m.needs_ground_truth,
                needs_llm=m.needs_llm,
                needs_embedder=m.needs_embedder,
                uses_top_k=m.uses_top_k,
                default=m.default,
            )
            for m in METRICS
        ],
        default_top_k=DEFAULT_TOP_K,
        label_rule=LABEL_RULE,
    )


@router.post("/run", response_model=RunOut, dependencies=[Depends(limit_model_calls)])
async def run(body: RunRequest, request: Request, user: CurrentUser, session: DbSession) -> RunOut:
    settings: Settings = request.app.state.settings
    item = EvaluateItem.model_validate(body.model_dump(include=set(EvaluateItem.model_fields)))
    await _count_calls(request, user, body.metrics, [item], body.model, body.embedding_model)
    await session.close()  # no connection is held while the model is waited for
    return await evaluation_service.run_single(settings, body, llm=_llm(request))


@router.post("/run/batch", response_model=BatchOut, dependencies=[Depends(limit_model_calls)])
async def run_batch(
    body: BatchRequest, request: Request, user: CurrentUser, session: DbSession
) -> BatchOut:
    settings: Settings = request.app.state.settings
    await _count_calls(request, user, body.metrics, body.items, body.model, body.embedding_model)
    await session.close()
    return await evaluation_service.run_batch(settings, body, llm=_llm(request))


@router.post("/chunk-quality", response_model=QualityOut, dependencies=[Depends(limit_model_calls)])
async def chunk_quality(
    body: QualityRequest, request: Request, user: CurrentUser, session: DbSession
) -> QualityOut:
    settings: Settings = request.app.state.settings
    if body.include_coherence:
        calls = call_estimates.paid_embedding(settings, body.embedding_model)
        await charge_estimate(request, user, calls)
    await session.close()
    return await evaluation_service.run_chunk_quality(settings, body)
