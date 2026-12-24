"""Pipeline presets under /api/v1/presets (F-PRE-01..03).

All routes need a signed-in user; `initialize` and PATCH need an admin. A preset the caller may not
see is 404. `preset_id` is a UUID or `default`. `/initialize` is declared before `/{preset_id}`.
"""

from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from retrivex.auth.deps import AdminUser, CurrentUser, DbSession, current_user
from retrivex.config import Settings
from retrivex.db.models.preset import Preset
from retrivex.presets import service
from retrivex.presets.graph import PresetCategory
from retrivex.schemas.common import Page
from retrivex.schemas.pipelines import ValidationOut
from retrivex.schemas.presets import (
    PresetApplied,
    PresetApply,
    PresetOut,
    PresetSeedOut,
    PresetSummaryOut,
    PresetUpdate,
)

router = APIRouter(prefix="/presets", tags=["presets"], dependencies=[Depends(current_user)])


def _detail(preset: Preset, settings: Settings) -> PresetOut:
    return PresetOut.model_validate(
        {
            **{name: getattr(preset, name) for name in PresetOut.model_fields},
            "recommended": service.recommended_view(preset.recommended, settings),
        }
    )


@router.get("", response_model=Page[PresetSummaryOut])
async def list_presets(
    user: CurrentUser,
    session: DbSession,
    category: PresetCategory | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    per_page: Annotated[int, Query(ge=1, le=100)] = 20,
) -> Page[PresetSummaryOut]:
    """By category, then name."""
    rows, total = await service.list_visible(session, user, category, page, per_page)
    items = [PresetSummaryOut.model_validate(r) for r in rows]
    return Page[PresetSummaryOut](items=items, total=total, page=page, per_page=per_page)


@router.post("/initialize", response_model=PresetSeedOut)
async def initialize_presets(admin: AdminUser, session: DbSession) -> PresetSeedOut:
    """Insert the builtins, and update those nobody edited from a newer version."""
    report = await service.seed(session)
    return PresetSeedOut(
        message=f"Loaded {report.inserted + report.updated} presets", **asdict(report)
    )


@router.get("/{preset_id}", response_model=PresetOut)
async def get_preset(
    preset_id: str, request: Request, user: CurrentUser, session: DbSession
) -> PresetOut:
    preset = await service.get_visible(session, user, preset_id)
    return _detail(preset, request.app.state.settings)


@router.patch("/{preset_id}", response_model=PresetOut)
async def update_preset(
    preset_id: str, body: PresetUpdate, request: Request, admin: AdminUser, session: DbSession
) -> PresetOut:
    """Edit a builtin. Seeding keeps the edit."""
    settings: Settings = request.app.state.settings
    changes = {name: getattr(body, name) for name in body.model_fields_set}
    preset = await service.update(session, settings, admin, preset_id, changes)
    return _detail(preset, settings)


@router.post("/{preset_id}/apply", response_model=PresetApplied, status_code=201)
async def apply_preset(
    preset_id: str, body: PresetApply, request: Request, user: CurrentUser, session: DbSession
) -> PresetApplied:
    """Create a draft pipeline from the preset. Nothing runs and no model is called."""
    applied = await service.apply(
        session,
        request.app.state.settings,
        user,
        preset_id,
        pipeline_name=body.pipeline_name,
        project_id=body.project_id,
        config_override=body.config_override,
        use_recommended=body.use_recommended,
    )
    return PresetApplied(
        message="Pipeline created from preset",
        pipeline_id=applied.pipeline.id,
        pipeline_name=applied.pipeline.name,
        validation=ValidationOut.model_validate(applied.validation.as_dict()),
    )
