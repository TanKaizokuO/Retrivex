"""Stored pipelines and their runs under /api/v1/pipelines, and the stateless
`/api/v1/pipeline/execute` (F-PRJ-06..09, F-PIP-08, F-PIP-09).

Pipelines are owned by the caller: a foreign id is 404. `/rules` and `/validate` are declared
before `/{pipeline_id}`.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request
from sqlalchemy import func, select

from retrivex.auth.deps import CurrentUser, DbSession, current_user
from retrivex.config import Settings
from retrivex.db.models.pipeline import Pipeline, PipelineVersion
from retrivex.errors import AppError, ErrorCode
from retrivex.pipeline.validate import rules_dict
from retrivex.ratelimit import limit_model_calls
from retrivex.schemas.common import MessageOut, Page
from retrivex.schemas.jobs import JobAccepted
from retrivex.schemas.pipelines import (
    PipelineCreate,
    PipelineExecuteRequest,
    PipelineOut,
    PipelineRunAccepted,
    PipelineRunOut,
    PipelineRunRequest,
    PipelineRunSummaryOut,
    PipelineStatus,
    PipelineSummaryOut,
    PipelineUpdate,
    RulesOut,
    ValidateRequest,
    ValidationOut,
    VersionDetailOut,
    VersionOut,
)
from retrivex.services import pipeline_service, pipeline_store

router = APIRouter(prefix="/pipelines", tags=["pipelines"], dependencies=[Depends(current_user)])
# `/pipeline`, singular: a graph that is not one of the stored pipelines (F-PRJ-09)
execute_router = APIRouter(
    prefix="/pipeline", tags=["pipelines"], dependencies=[Depends(current_user)]
)

MAX_VERSION_NUMBER = 2**31 - 1  # the column's


@router.get("/rules", response_model=RulesOut)
async def pipeline_rules() -> RulesOut:
    """Node types, allowed connections and limits: the same for every user and environment."""
    return RulesOut.model_validate(rules_dict())


@router.post("/validate", response_model=ValidationOut)
async def validate_pipeline(
    body: ValidateRequest, request: Request, user: CurrentUser, session: DbSession
) -> ValidationOut:
    """Check a graph without saving it. A bad node is a finding in a 200 response. No model is
    called."""
    settings: Settings = request.app.state.settings
    report = await pipeline_store.validate(
        session,
        settings,
        user,
        {"nodes": body.nodes, "edges": body.edges, "settings": body.settings},
        body.project_id,
        body.for_run,
    )
    return ValidationOut.model_validate(report.as_dict())


@router.post("", response_model=PipelineOut, status_code=201)
async def create_pipeline(body: PipelineCreate, user: CurrentUser, session: DbSession) -> Pipeline:
    return await pipeline_store.create(
        session,
        user,
        name=body.name,
        description=body.description,
        project_id=body.project_id,
        graph=body.graph(),
    )


@router.get("", response_model=Page[PipelineSummaryOut])
async def list_pipelines(
    user: CurrentUser,
    session: DbSession,
    page: Annotated[int, Query(ge=1)] = 1,
    per_page: Annotated[int, Query(ge=1, le=100)] = 20,
    project_id: uuid.UUID | None = None,
    status: PipelineStatus | None = None,
) -> Page[PipelineSummaryOut]:
    """The caller's pipelines, newest first by `updated_at`."""
    conditions = [Pipeline.owner_id == user.id]
    if project_id is not None:
        await pipeline_store.check_project(session, user, project_id)
        conditions.append(Pipeline.project_id == project_id)
    if status is not None:
        conditions.append(Pipeline.status == status)
    total = (
        await session.execute(select(func.count()).select_from(Pipeline).where(*conditions))
    ).scalar_one()
    # counted by the database: a list never loads graphs
    columns = [c for c in Pipeline.__table__.c if c.name not in pipeline_store.GRAPH_KEYS]
    rows = (
        await session.execute(
            select(*columns, func.jsonb_array_length(Pipeline.nodes).label("node_count"))
            .where(*conditions)
            .order_by(Pipeline.updated_at.desc(), Pipeline.id)
            .limit(per_page)
            .offset((page - 1) * per_page)
        )
    ).all()
    items = [PipelineSummaryOut.model_validate(p) for p in rows]
    return Page[PipelineSummaryOut](items=items, total=total, page=page, per_page=per_page)


@router.get("/{pipeline_id}", response_model=PipelineOut)
async def get_pipeline(pipeline_id: uuid.UUID, user: CurrentUser, session: DbSession) -> Pipeline:
    return await pipeline_store.get_pipeline(session, user, pipeline_id)


@router.patch("/{pipeline_id}", response_model=PipelineOut)
async def update_pipeline(
    pipeline_id: uuid.UUID, body: PipelineUpdate, user: CurrentUser, session: DbSession
) -> Pipeline:
    sent = body.model_fields_set - {"expected_version"}
    changes = {name: getattr(body, name) for name in sent}
    return await pipeline_store.update(
        session, user, pipeline_id, changes, expected_version=body.expected_version
    )


@router.delete("/{pipeline_id}", response_model=MessageOut)
async def delete_pipeline(
    pipeline_id: uuid.UUID, user: CurrentUser, session: DbSession
) -> MessageOut:
    """Delete the pipeline with its versions, runs and logs."""
    pipeline = await pipeline_store.get_pipeline(session, user, pipeline_id)
    await pipeline_store.delete(session, pipeline)
    return MessageOut(message="Pipeline deleted")


@router.get("/{pipeline_id}/versions", response_model=Page[VersionOut])
async def list_versions(
    pipeline_id: uuid.UUID,
    user: CurrentUser,
    session: DbSession,
    page: Annotated[int, Query(ge=1)] = 1,
    per_page: Annotated[int, Query(ge=1, le=100)] = 20,
) -> Page[VersionOut]:
    """Newest first."""
    await pipeline_store.require_pipeline(session, user, pipeline_id)
    condition = PipelineVersion.pipeline_id == pipeline_id
    total = (
        await session.execute(select(func.count()).select_from(PipelineVersion).where(condition))
    ).scalar_one()
    nodes = func.jsonb_array_length(PipelineVersion.config["nodes"])
    rows = (
        await session.execute(
            select(
                PipelineVersion.id,
                PipelineVersion.version_number,
                PipelineVersion.created_at,
                nodes.label("node_count"),
            )
            .where(condition)
            .order_by(PipelineVersion.version_number.desc())
            .limit(per_page)
            .offset((page - 1) * per_page)
        )
    ).all()
    return Page[VersionOut](
        items=[VersionOut.model_validate(r) for r in rows],
        total=total,
        page=page,
        per_page=per_page,
    )


@router.get("/{pipeline_id}/versions/{number}", response_model=VersionDetailOut)
async def get_version(
    pipeline_id: uuid.UUID,
    number: Annotated[int, Path(ge=1, le=MAX_VERSION_NUMBER)],
    user: CurrentUser,
    session: DbSession,
) -> VersionDetailOut:
    pipeline = await pipeline_store.get_pipeline(session, user, pipeline_id)
    row = (
        await session.execute(
            select(PipelineVersion).where(
                PipelineVersion.pipeline_id == pipeline.id,
                PipelineVersion.version_number == number,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "Version not found",
            details={"resource": "pipeline_version", "id": str(number)},
        )
    return VersionDetailOut.model_validate(row)


@router.post(
    "/{pipeline_id}/runs",
    response_model=PipelineRunAccepted,
    status_code=202,
    dependencies=[Depends(limit_model_calls)],
)
async def start_run(
    pipeline_id: uuid.UUID,
    body: PipelineRunRequest,
    request: Request,
    user: CurrentUser,
    session: DbSession,
) -> PipelineRunAccepted:
    """Queue a run of the pipeline's current version. Progress is on the job (`/jobs/{id}` and its
    events); the result is on the run. 400 for an invalid graph or no query, 409 while the project
    is being chunked or run, or the pipeline is running."""
    pipeline = await pipeline_store.get_pipeline(session, user, pipeline_id)
    run = await pipeline_service.start_run(
        session,
        request.app.state.settings,
        request.app.state.usage,
        user,
        pipeline,
        body,
    )
    assert run.job_id is not None
    return PipelineRunAccepted(job_id=run.job_id, run_id=run.id)


@router.get("/{pipeline_id}/runs", response_model=Page[PipelineRunSummaryOut])
async def list_runs(
    pipeline_id: uuid.UUID,
    user: CurrentUser,
    session: DbSession,
    page: Annotated[int, Query(ge=1)] = 1,
    per_page: Annotated[int, Query(ge=1, le=100)] = 20,
) -> Page[PipelineRunSummaryOut]:
    """Newest first."""
    pipeline = await pipeline_store.get_pipeline(session, user, pipeline_id)
    items, total = await pipeline_service.list_runs(session, pipeline, page, per_page)
    return Page[PipelineRunSummaryOut](items=items, total=total, page=page, per_page=per_page)


@router.get("/{pipeline_id}/runs/{run_id}", response_model=PipelineRunOut)
async def get_run(
    pipeline_id: uuid.UUID, run_id: uuid.UUID, user: CurrentUser, session: DbSession
) -> PipelineRunOut:
    pipeline = await pipeline_store.get_pipeline(session, user, pipeline_id)
    return await pipeline_service.get_run(session, pipeline, run_id)


@router.post(
    "/{pipeline_id}/runs/{run_id}/resume",
    response_model=PipelineRunAccepted,
    status_code=202,
    dependencies=[Depends(limit_model_calls)],
)
async def resume_run(
    pipeline_id: uuid.UUID,
    run_id: uuid.UUID,
    request: Request,
    user: CurrentUser,
    session: DbSession,
) -> PipelineRunAccepted:
    """Run what a failed or cancelled run did not finish, as a new job on the same run. 409 for a
    run in any other state, or while the project is being chunked or run."""
    pipeline = await pipeline_store.get_pipeline(session, user, pipeline_id)
    run = await pipeline_service.resume_run(
        session,
        request.app.state.settings,
        request.app.state.usage,
        user,
        pipeline,
        run_id,
    )
    assert run.job_id is not None
    return PipelineRunAccepted(job_id=run.job_id, run_id=run.id)


@router.post(
    "/{pipeline_id}/nodes/{node_id}/run",
    response_model=PipelineRunAccepted,
    status_code=202,
    dependencies=[Depends(limit_model_calls)],
)
async def run_node(
    pipeline_id: uuid.UUID,
    node_id: Annotated[str, Path(max_length=64)],
    body: PipelineRunRequest,
    request: Request,
    user: CurrentUser,
    session: DbSession,
) -> PipelineRunAccepted:
    """Queue a run of one node of the current version with its ancestors, as a run of mode
    `node`. A `query` is needed only from the retriever on."""
    pipeline = await pipeline_store.get_pipeline(session, user, pipeline_id)
    run = await pipeline_service.start_run(
        session,
        request.app.state.settings,
        request.app.state.usage,
        user,
        pipeline,
        body,
        node_id=node_id,
    )
    assert run.job_id is not None
    return PipelineRunAccepted(job_id=run.job_id, run_id=run.id)


@execute_router.post(
    "/execute",
    response_model=JobAccepted,
    status_code=202,
    dependencies=[Depends(limit_model_calls)],
)
async def execute_pipeline(
    body: PipelineExecuteRequest, request: Request, user: CurrentUser, session: DbSession
) -> JobAccepted:
    """Run a graph that is not stored. The job result is `{status, results, errors}` by node id;
    no pipeline or run is written."""
    job_id = await pipeline_service.queue_execute(
        session, request.app.state.settings, request.app.state.usage, user, body
    )
    return JobAccepted(job_id=job_id)
