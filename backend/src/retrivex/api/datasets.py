"""Datasets under /api/v1 (X-BEN-01, X-BEN-02) and project sample queries (F-PRJ-03).

Datasets are owned by the caller (a foreign id is 404). Importing reads JSONL; synthesizing is a
job (202 `{job_id}`) and counts as a model-calling route.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from pydantic_core import to_json
from sqlalchemy import func, or_, select

from retrivex.auth.deps import CurrentUser, DbSession, current_user, owned_or_404
from retrivex.bench import synth
from retrivex.bench.golden import GoldenError, parse_jsonl
from retrivex.body_limit import DATASET_IMPORT_MAX_BYTES as MAX_IMPORT_BYTES
from retrivex.body_limit import MB
from retrivex.db.models.dataset import TestDataset
from retrivex.db.models.project import Project
from retrivex.errors import AppError, ErrorCode
from retrivex.ratelimit import limit_model_calls
from retrivex.schemas.common import MessageOut, Page
from retrivex.schemas.datasets import (
    MAX_ITEMS,
    DatasetCreate,
    DatasetDetail,
    DatasetOut,
    DatasetUpdate,
    SampleQueriesOut,
    SynthesizeRequest,
    UnresolvedEvidence,
)
from retrivex.schemas.jobs import JobAccepted
from retrivex.services import call_estimates, dataset_service, quota, sample_queries

router = APIRouter(tags=["datasets"], dependencies=[Depends(current_user)])

# Room for an edit to grow the items before the request no longer fits.
EDIT_MARGIN_BYTES = 64 * 1024


def _out(dataset: TestDataset) -> DatasetOut:
    return DatasetOut(
        id=dataset.id,
        project_id=dataset.project_id,
        name=dataset.name,
        description=dataset.description,
        source=dataset.source,
        item_count=len(dataset.items),
        created_at=dataset.created_at,
        updated_at=dataset.updated_at,
    )


def _detail(
    dataset: TestDataset, unresolved: list[UnresolvedEvidence] | None = None
) -> DatasetDetail:
    return DatasetDetail(
        **_out(dataset).model_dump(),
        items=dataset_service.stored_items(dataset),
        unresolved=unresolved or [],
    )


async def _check_project(
    session: DbSession, user: CurrentUser, project_id: uuid.UUID | None
) -> None:
    if project_id is not None:
        await owned_or_404(session, Project, project_id, user, resource="project")


@router.post("/datasets", response_model=DatasetDetail, status_code=201)
async def create_dataset(
    body: DatasetCreate, request: Request, user: CurrentUser, session: DbSession
) -> DatasetDetail:
    await _check_project(session, user, body.project_id)
    rows, unresolved = await dataset_service.prepare_items(session, body.project_id, body.items)
    await quota.reserve_dataset(session, request.app.state.settings, user.id)
    dataset = TestDataset(
        owner_id=user.id,
        project_id=body.project_id,
        name=body.name,
        description=body.description,
        items=rows,
        source="manual",
    )
    session.add(dataset)
    await session.commit()
    return _detail(dataset, unresolved)


def _check_editable(rows: list[dict[str, object]], max_json_mb: int) -> None:
    """An edit sends every item back as one JSON request, which has its own size limit."""
    if len(to_json({"items": rows})) > max_json_mb * MB - EDIT_MARGIN_BYTES:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"The items take more than {max_json_mb} MB when sent back for an edit, so the "
            "dataset could never be edited; split the file",
        )


@router.post("/datasets/import", response_model=DatasetDetail, status_code=201)
async def import_dataset(
    request: Request,
    user: CurrentUser,
    session: DbSession,
    file: Annotated[UploadFile, File(description="JSONL: one golden item per line")],
    name: Annotated[str, Form(min_length=1, max_length=255)],
    description: Annotated[str | None, Form()] = None,
    project_id: Annotated[uuid.UUID | None, Form()] = None,
) -> DatasetDetail:
    """Import a golden JSONL file (`{id, group, question, answer, evidence, doc, source}` per
    line). A bad line is a 400 naming the line and the fields; evidence quotes not found in the
    project's documents are listed in `unresolved`."""
    await _check_project(session, user, project_id)
    for field, value in (("name", name), ("description", description)):
        if value is not None and "\x00" in value:
            raise AppError(ErrorCode.BAD_REQUEST, f"{field} cannot hold a NUL character")
    data = await file.read(MAX_IMPORT_BYTES + 1)
    if len(data) > MAX_IMPORT_BYTES:
        raise AppError(ErrorCode.BAD_REQUEST, "The file is larger than 10 MB")
    try:
        items = parse_jsonl(data.decode("utf-8-sig"))
    except UnicodeDecodeError as exc:
        raise AppError(ErrorCode.BAD_REQUEST, "The file is not valid UTF-8") from exc
    except GoldenError as exc:
        raise AppError(ErrorCode.BAD_REQUEST, str(exc)) from exc
    if not items:
        raise AppError(ErrorCode.BAD_REQUEST, "The file has no items")
    if len(items) > MAX_ITEMS:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"A dataset holds at most {MAX_ITEMS} items; the file has {len(items)}",
        )
    rows, unresolved = await dataset_service.prepare_items(session, project_id, items)
    _check_editable(rows, request.app.state.settings.max_json_body_mb)
    await quota.reserve_dataset(session, request.app.state.settings, user.id)
    dataset = TestDataset(
        owner_id=user.id,
        project_id=project_id,
        name=name.strip(),
        description=description,
        items=rows,
        source="imported",
    )
    session.add(dataset)
    await session.commit()
    return _detail(dataset, unresolved)


@router.get("/datasets", response_model=Page[DatasetOut])
async def list_datasets(
    user: CurrentUser,
    session: DbSession,
    page: Annotated[int, Query(ge=1)] = 1,
    per_page: Annotated[int, Query(ge=1, le=100)] = 20,
    project_id: uuid.UUID | None = None,
    include_unassigned: bool = False,
) -> Page[DatasetOut]:
    """`project_id` lists that project's datasets; with `include_unassigned` those without a
    project follow them (both can be run against it)."""
    conditions = [TestDataset.owner_id == user.id]
    order = [TestDataset.updated_at.desc(), TestDataset.id]
    if project_id is not None:
        match = TestDataset.project_id == project_id
        if include_unassigned:
            await _check_project(session, user, project_id)
            match = or_(match, TestDataset.project_id.is_(None))
            order.insert(0, TestDataset.project_id.is_(None))  # the project's own first
        conditions.append(match)
    total = (
        await session.execute(select(func.count()).select_from(TestDataset).where(*conditions))
    ).scalar_one()
    rows = (
        await session.execute(
            select(TestDataset)
            .where(*conditions)
            .order_by(*order)
            .limit(per_page)
            .offset((page - 1) * per_page)
        )
    ).scalars()
    return Page[DatasetOut](
        items=[_out(d) for d in rows], total=total, page=page, per_page=per_page
    )


@router.get("/datasets/{dataset_id}", response_model=DatasetDetail)
async def get_dataset(
    dataset_id: uuid.UUID, user: CurrentUser, session: DbSession
) -> DatasetDetail:
    dataset = await owned_or_404(session, TestDataset, dataset_id, user, resource="dataset")
    return _detail(dataset)


@router.patch("/datasets/{dataset_id}", response_model=DatasetDetail)
async def update_dataset(
    dataset_id: uuid.UUID, body: DatasetUpdate, user: CurrentUser, session: DbSession
) -> DatasetDetail:
    dataset = await owned_or_404(session, TestDataset, dataset_id, user, resource="dataset")
    changes = body.model_dump(exclude_unset=True, exclude={"items"})
    if "name" in changes and changes["name"] is None:
        raise AppError(ErrorCode.BAD_REQUEST, "name cannot be null")
    for field, value in changes.items():
        setattr(dataset, field, value)
    unresolved: list[UnresolvedEvidence] = []
    if body.items is not None:
        dataset.items, unresolved = await dataset_service.prepare_items(
            session, dataset.project_id, body.items
        )
    await session.commit()
    return _detail(dataset, unresolved)


@router.delete("/datasets/{dataset_id}", response_model=MessageOut)
async def delete_dataset(
    dataset_id: uuid.UUID, user: CurrentUser, session: DbSession
) -> MessageOut:
    dataset = await owned_or_404(session, TestDataset, dataset_id, user, resource="dataset")
    await session.delete(dataset)
    await session.commit()
    return MessageOut(message="Dataset deleted")


@router.post(
    "/projects/{project_id}/datasets/synthesize",
    response_model=JobAccepted,
    status_code=202,
    dependencies=[Depends(limit_model_calls)],
)
async def synthesize_dataset(
    project_id: uuid.UUID,
    body: SynthesizeRequest,
    request: Request,
    user: CurrentUser,
    session: DbSession,
) -> JobAccepted:
    """Queue `dataset.synthesize`: question and answer pairs with evidence from the project's
    documents, stored as a `synthetic` dataset (the dataset id is in the job result)."""
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    settings = request.app.state.settings
    await quota.require_dataset_room(session, settings, user.id, pending=dataset_service.JOB_KIND)
    if body.mode != "offline":
        calls = synth.max_llm_calls(body.n)
        paid = call_estimates.paid_llm(settings)
        await request.app.state.usage.require(user.id, paid * calls)
    job_id = await dataset_service.enqueue_synthesis(session, settings, user, project, body)
    return JobAccepted(job_id=job_id)


@router.get("/projects/{project_id}/sample-queries", response_model=SampleQueriesOut)
async def get_sample_queries(
    project_id: uuid.UUID, user: CurrentUser, session: DbSession
) -> SampleQueriesOut:
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    return SampleQueriesOut(queries=await sample_queries.sample_queries(session, project))
