"""Stored evaluation runs under /api/v1/evaluations (F-EVL-09).

Create returns 202 `{job_id}` plus the record location in the job result; the record itself is
`GET /evaluations/{id}`. Runs are owned by the caller (a foreign id is 404). Benchmark rows share
the table but are only reachable through the benchmark routes.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select

from retrivex.auth.deps import CurrentUser, DbSession, current_user, owned_or_404
from retrivex.config import Settings
from retrivex.db.models.dataset import TestDataset
from retrivex.db.models.evaluation import Evaluation, EvaluationResult
from retrivex.db.models.project import Project
from retrivex.errors import AppError, ErrorCode
from retrivex.evaluation import runner
from retrivex.providers.allowlist import check_llm_model
from retrivex.ratelimit import limit_model_calls
from retrivex.schemas.common import MessageOut, Page
from retrivex.schemas.evaluations import (
    EvaluationCreate,
    EvaluationOut,
    EvaluationResultOut,
    EvaluationStatus,
    ResultSide,
)
from retrivex.services import evaluation_runs

router = APIRouter(tags=["evaluations"], dependencies=[Depends(current_user)])


def evaluation_out(run: Evaluation) -> EvaluationOut:
    out = EvaluationOut.model_validate(run)
    if run.summary.get("unpriced_items"):
        out.total_cost_usd = None  # the column holds the sum of the known costs only
    if run.comparison_scores is not None:
        out.delta = runner.delta(run.aggregate_scores, run.comparison_scores)
    return out


async def evaluation_or_404(
    session: DbSession, user: CurrentUser, evaluation_id: uuid.UUID
) -> Evaluation:
    run = await owned_or_404(session, Evaluation, evaluation_id, user, resource="evaluation")
    if run.kind != "evaluation":
        raise AppError(
            ErrorCode.NOT_FOUND,
            "Evaluation not found",
            details={"resource": "evaluation", "id": str(evaluation_id)},
        )
    return run


@router.post(
    "/evaluations",
    response_model=EvaluationOut,
    status_code=202,
    dependencies=[Depends(limit_model_calls)],
)
async def create_evaluation(
    body: EvaluationCreate, request: Request, user: CurrentUser, session: DbSession
) -> EvaluationOut:
    """Queue `evaluation.run` for `config` (and `comparison_config`) over the dataset. The 202 body
    is the `pending` record: poll it (or `job_id` under /jobs) until `completed` or `failed`."""
    project = await owned_or_404(session, Project, body.project_id, user, resource="project")
    dataset = await owned_or_404(session, TestDataset, body.dataset_id, user, resource="dataset")
    settings: Settings = request.app.state.settings
    calls = 0
    check_llm_model(settings, body.grader_model)
    for config in (body.config, body.comparison_config):
        if config is not None:
            evaluation_runs.check_run_models(settings, config)
            calls += evaluation_runs.evaluation_calls(settings, project, len(dataset.items), config)
    await request.app.state.usage.require(user.id, calls)
    run = await evaluation_runs.enqueue_evaluation(session, settings, user, project, dataset, body)
    return evaluation_out(run)


@router.get("/evaluations", response_model=Page[EvaluationOut])
async def list_evaluations(
    user: CurrentUser,
    session: DbSession,
    page: Annotated[int, Query(ge=1)] = 1,
    per_page: Annotated[int, Query(ge=1, le=100)] = 20,
    project_id: uuid.UUID | None = None,
    dataset_id: uuid.UUID | None = None,
    status: EvaluationStatus | None = None,
) -> Page[EvaluationOut]:
    conditions = [Evaluation.owner_id == user.id, Evaluation.kind == "evaluation"]
    if project_id is not None:
        conditions.append(Evaluation.project_id == project_id)
    if dataset_id is not None:
        conditions.append(Evaluation.dataset_id == dataset_id)
    if status is not None:
        conditions.append(Evaluation.status == status)
    total = (
        await session.execute(select(func.count()).select_from(Evaluation).where(*conditions))
    ).scalar_one()
    rows = (
        await session.execute(
            select(Evaluation)
            .where(*conditions)
            .order_by(Evaluation.created_at.desc(), Evaluation.id)
            .limit(per_page)
            .offset((page - 1) * per_page)
        )
    ).scalars()
    return Page[EvaluationOut](
        items=[evaluation_out(r) for r in rows], total=total, page=page, per_page=per_page
    )


@router.get("/evaluations/{evaluation_id}", response_model=EvaluationOut)
async def get_evaluation(
    evaluation_id: uuid.UUID, user: CurrentUser, session: DbSession
) -> EvaluationOut:
    return evaluation_out(await evaluation_or_404(session, user, evaluation_id))


@router.get("/evaluations/{evaluation_id}/results", response_model=Page[EvaluationResultOut])
async def list_evaluation_results(
    evaluation_id: uuid.UUID,
    user: CurrentUser,
    session: DbSession,
    page: Annotated[int, Query(ge=1)] = 1,
    per_page: Annotated[int, Query(ge=1, le=100)] = 50,
    side: ResultSide | None = None,
) -> Page[EvaluationResultOut]:
    """Per-item results in creation order (the primary config first, then the comparison)."""
    run = await evaluation_or_404(session, user, evaluation_id)
    conditions = [EvaluationResult.evaluation_id == run.id]
    if side is not None:
        conditions.append(EvaluationResult.side == side)
    total = (
        await session.execute(select(func.count()).select_from(EvaluationResult).where(*conditions))
    ).scalar_one()
    rows = (
        await session.execute(
            select(EvaluationResult)
            .where(*conditions)
            .order_by(EvaluationResult.created_at, EvaluationResult.id)
            .limit(per_page)
            .offset((page - 1) * per_page)
        )
    ).scalars()
    return Page[EvaluationResultOut](
        items=[EvaluationResultOut.model_validate(r) for r in rows],
        total=total,
        page=page,
        per_page=per_page,
    )


@router.delete("/evaluations/{evaluation_id}", response_model=MessageOut)
async def delete_evaluation(
    evaluation_id: uuid.UUID, user: CurrentUser, session: DbSession
) -> MessageOut:
    run = await evaluation_or_404(session, user, evaluation_id)
    await evaluation_runs.delete_run(session, run)
    return MessageOut(message="Evaluation deleted")
