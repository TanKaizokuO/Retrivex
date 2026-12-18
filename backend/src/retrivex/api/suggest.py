"""Suggestion endpoints: the document profiler (F-SUG-01, F-SUG-02)."""

from fastapi import APIRouter, Depends, Request

from retrivex.analysis import service
from retrivex.auth.deps import current_user
from retrivex.config import Settings
from retrivex.schemas.analysis import ProfileOut, ProfileRequest

router = APIRouter(prefix="/suggest", tags=["suggest"], dependencies=[Depends(current_user)])


@router.post("/profile", response_model=ProfileOut)
async def profile(body: ProfileRequest, request: Request) -> ProfileOut:
    """A fast, model-free profile of raw text (at most 500,000 characters; longer is 422).
    `doc_type` is classified when absent; `doc_type_source` and `doc_type_confidence` say how."""
    settings: Settings = request.app.state.settings
    return ProfileOut.model_validate(await service.profile(settings, body.text, body.doc_type))
