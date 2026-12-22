"""Suggestion endpoints: the document profiler (F-SUG-01, F-SUG-02) and strategy suggestions
(F-SUG-03, F-SUG-04, F-SUG-06)."""

from fastapi import APIRouter, Depends, Request

from retrivex.analysis import service
from retrivex.auth.deps import current_user
from retrivex.config import Settings
from retrivex.schemas.analysis import ProfileOut, ProfileRequest
from retrivex.schemas.recommend import SuggestRecommendOut, SuggestRecommendRequest
from retrivex.services import recommend_service

router = APIRouter(prefix="/suggest", tags=["suggest"], dependencies=[Depends(current_user)])


@router.post("/profile", response_model=ProfileOut)
async def profile(body: ProfileRequest, request: Request) -> ProfileOut:
    """A fast, model-free profile of raw text (at most 500,000 characters; longer is 422).
    `doc_type` is classified when absent; `doc_type_source` and `doc_type_confidence` say how."""
    settings: Settings = request.app.state.settings
    return ProfileOut.model_validate(await service.profile(settings, body.text, body.doc_type))


@router.post("/recommend", response_model=SuggestRecommendOut)
async def recommend(body: SuggestRecommendRequest, request: Request) -> SuggestRecommendOut:
    """A primary recommendation for `text` or a `profile`, and two alternatives for other
    document types ranked by how relevant they are to the profile."""
    settings: Settings = request.app.state.settings
    options = body.model_dump(exclude={"text", "profile", "doc_type"})
    result = await recommend_service.suggest_recommend(
        settings,
        text=body.text,
        profile=body.profile.model_dump() if body.profile else None,
        doc_type=body.doc_type,
        **options,
    )
    return SuggestRecommendOut.model_validate(result)
