"""Stateless evaluation endpoints under /api/v1/evaluate (F-EVL-01 .. F-EVL-08).

Nothing is stored. A metric that cannot be computed is reported `skipped` or `error` per metric;
a model that is not configured is 503 before any call; `context_recall` requested without a ground
truth is 422.
"""

from fastapi import APIRouter, Depends, Request

from retrivex.auth.deps import current_user
from retrivex.config import Settings
from retrivex.evaluation.metrics import DEFAULT_TOP_K, METRICS
from retrivex.providers.llm.base import LLM
from retrivex.ratelimit import limit_model_calls
from retrivex.schemas.evaluate import (
    BatchOut,
    BatchRequest,
    MetricInfoOut,
    MetricsOut,
    QualityOut,
    QualityRequest,
    RunOut,
    RunRequest,
)
from retrivex.services import evaluation_service

router = APIRouter(prefix="/evaluate", tags=["evaluate"], dependencies=[Depends(current_user)])

LABEL_RULE = (
    "Relevance labels are booleans; an integer counts as true when greater than 0. A label "
    "metric needs every chunk labelled: otherwise it is reported as skipped (no chunk is "
    "coerced to false)."
)


def _llm(request: Request) -> LLM | None:
    return getattr(request.app.state, "llm", None)  # tests may inject one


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
async def run(body: RunRequest, request: Request) -> RunOut:
    settings: Settings = request.app.state.settings
    return await evaluation_service.run_single(settings, body, llm=_llm(request))


@router.post("/run/batch", response_model=BatchOut, dependencies=[Depends(limit_model_calls)])
async def run_batch(body: BatchRequest, request: Request) -> BatchOut:
    settings: Settings = request.app.state.settings
    return await evaluation_service.run_batch(settings, body, llm=_llm(request))


@router.post("/chunk-quality", response_model=QualityOut, dependencies=[Depends(limit_model_calls)])
async def chunk_quality(body: QualityRequest, request: Request) -> QualityOut:
    settings: Settings = request.app.state.settings
    return await evaluation_service.run_chunk_quality(settings, body)
