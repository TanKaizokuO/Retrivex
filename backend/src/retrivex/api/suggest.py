"""Suggestion endpoints: the document profiler (F-SUG-01, F-SUG-02) and strategy suggestions
(F-SUG-03, F-SUG-04, F-SUG-06) and the explanation of one (F-SUG-05)."""

from fastapi import APIRouter, Depends, Request

from retrivex.analysis import service
from retrivex.api.disconnect import while_connected
from retrivex.auth.deps import DbSession, current_user
from retrivex.config import Settings
from retrivex.providers.errors import ProviderUnavailable
from retrivex.providers.llm.base import LLM, get_llm
from retrivex.ratelimit import limit_model_calls
from retrivex.recommend.explain import explain
from retrivex.schemas.analysis import ProfileOut, ProfileRequest
from retrivex.schemas.recommend import (
    ExplainOut,
    ExplainRequest,
    SuggestRecommendOut,
    SuggestRecommendRequest,
)
from retrivex.services import recommend_service

router = APIRouter(prefix="/suggest", tags=["suggest"], dependencies=[Depends(current_user)])
# Each route closes the session first: the connection that read the signed-in user must not be
# held while a compute slot or the model is waited for.


@router.post("/profile", response_model=ProfileOut)
async def profile(body: ProfileRequest, request: Request, session: DbSession) -> ProfileOut:
    """A fast, model-free profile of raw text (at most 500,000 characters; longer is 422).
    `doc_type` is classified when absent; `doc_type_source` and `doc_type_confidence` say how."""
    settings: Settings = request.app.state.settings
    await session.close()
    result = await while_connected(request, service.profile(settings, body.text, body.doc_type))
    return ProfileOut.model_validate(result)


@router.post("/recommend", response_model=SuggestRecommendOut)
async def recommend(
    body: SuggestRecommendRequest, request: Request, session: DbSession
) -> SuggestRecommendOut:
    """A primary recommendation for `text` or a `profile`, and two alternatives for other
    document types ranked by how relevant they are to the profile."""
    settings: Settings = request.app.state.settings
    options = body.model_dump(exclude={"text", "profile", "doc_type"})
    await session.close()
    work = recommend_service.suggest_recommend(
        settings,
        text=body.text,
        profile=body.profile.model_dump() if body.profile else None,
        doc_type=body.doc_type,
        **options,
    )
    result = await while_connected(request, work)
    return SuggestRecommendOut.model_validate(result)


@router.post("/explain", response_model=ExplainOut, dependencies=[Depends(limit_model_calls)])
async def explain_recommendation(
    body: ExplainRequest, request: Request, session: DbSession
) -> ExplainOut:
    """A short prose explanation of a recommendation. `source` is `llm`, or `rules` with the
    `reason` the model's text is not available."""
    settings: Settings = request.app.state.settings
    llm: LLM | None = None
    llm_error: str | None = None
    try:
        llm = get_llm(settings)
    except ProviderUnavailable:
        llm_error = "not_configured"
    await session.close()
    profile = body.profile.model_dump(exclude_none=True, exclude={"content_signals"})
    result = await explain(llm, profile, body.recommendation.model_dump(), llm_error=llm_error)
    return ExplainOut.model_validate(result)
