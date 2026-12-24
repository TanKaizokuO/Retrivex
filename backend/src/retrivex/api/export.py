"""Code export of a stored pipeline (F-EXP-01, F-EXP-02, F-EXP-05): the files, a ZIP, or the
Docker files alone. A foreign id is 404. No model is called."""

import uuid

from fastapi import APIRouter, Depends, Request, Response

from retrivex.auth.deps import CurrentUser, DbSession, current_user
from retrivex.config import Settings
from retrivex.export import generator
from retrivex.schemas.export import ExportOut
from retrivex.services import export_service

router = APIRouter(prefix="/pipelines", tags=["export"], dependencies=[Depends(current_user)])


@router.post("/{pipeline_id}/export", response_model=ExportOut)
async def export_files(
    pipeline_id: uuid.UUID, request: Request, user: CurrentUser, session: DbSession
) -> ExportOut:
    """The saved pipeline as a Python project: path to content. 422 (`reason`
    `export_unsupported`) for a graph that cannot become an app."""
    settings: Settings = request.app.state.settings
    files = await export_service.export_pipeline(
        session, settings, user, pipeline_id, generator.generate
    )
    return ExportOut(files=files)


@router.post(
    "/{pipeline_id}/export.zip",
    response_class=Response,
    responses={200: {"content": {"application/zip": {}}, "description": "The project, zipped"}},
)
async def export_zip(
    pipeline_id: uuid.UUID, request: Request, user: CurrentUser, session: DbSession
) -> Response:
    """The same files as one ZIP, its entries at the root; the same bytes every time."""
    settings: Settings = request.app.state.settings
    data = await export_service.export_pipeline(
        session,
        settings,
        user,
        pipeline_id,
        lambda config: generator.to_zip(generator.generate(config)),
    )
    disposition = f'attachment; filename="{generator.ZIP_NAME}"'
    return Response(
        data, media_type="application/zip", headers={"Content-Disposition": disposition}
    )


@router.post("/{pipeline_id}/export/docker", response_model=ExportOut)
async def export_docker(
    pipeline_id: uuid.UUID, request: Request, user: CurrentUser, session: DbSession
) -> ExportOut:
    """`Dockerfile`, `compose.yaml` and `.env.example` of the same project."""
    settings: Settings = request.app.state.settings
    files = await export_service.export_pipeline(
        session, settings, user, pipeline_id, generator.docker_files
    )
    return ExportOut(files=files)
