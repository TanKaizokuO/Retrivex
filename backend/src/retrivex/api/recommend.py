"""Recommendation and vocabulary endpoints (F-REC-01 .. F-REC-08). Rule-based, no model calls."""

import uuid

from fastapi import APIRouter, Depends, Request

from retrivex.auth.deps import CurrentUser, DbSession, current_user, owned_or_404
from retrivex.config import Settings
from retrivex.db.models.project import Project
from retrivex.recommend.choices import choices_from
from retrivex.schemas.recommend import (
    ProjectRecommendRequest,
    RecommendationAnswerOut,
    RecommendationOut,
    RecommendRequest,
    VocabularyOut,
)
from retrivex.services import recommend_service

router = APIRouter(tags=["recommendation"], dependencies=[Depends(current_user)])


@router.post("/recommend", response_model=RecommendationAnswerOut)
async def recommend(body: RecommendRequest, request: Request) -> RecommendationAnswerOut:
    """A pipeline recommendation from a content profile or from stated requirements."""
    settings: Settings = request.app.state.settings
    options = body.model_dump(exclude={"profile", "doc_type"})
    result = await recommend_service.recommend(
        settings,
        profile=body.profile.model_dump() if body.profile else None,
        doc_type=body.doc_type,
        **options,
    )
    return RecommendationAnswerOut.model_validate({**result, "choices": choices_from(result)})


@router.post("/projects/{project_id}/recommend", response_model=RecommendationOut)
async def recommend_project(
    project_id: uuid.UUID,
    request: Request,
    user: CurrentUser,
    session: DbSession,
    body: ProjectRecommendRequest | None = None,
) -> RecommendationOut:
    """Recommend from the project's analysis and store it in `analysis_result.recommendation`.
    A project that has not been analysed is 400 (`not_analyzed`)."""
    project = await owned_or_404(session, Project, project_id, user, resource="project")
    settings: Settings = request.app.state.settings
    options = (body or ProjectRecommendRequest()).model_dump()
    result = await recommend_service.recommend_project(session, settings, project, **options)
    return RecommendationOut.model_validate(result)


@router.get("/vocabulary", response_model=VocabularyOut)
async def vocabulary(request: Request) -> VocabularyOut:
    """Every technique and node type with whether it can run here, plus enums and defaults."""
    settings: Settings = request.app.state.settings
    return VocabularyOut.model_validate(recommend_service.describe_vocabulary(settings))
