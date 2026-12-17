"""Embedding model catalogue under /api/v1/embeddings (F-EMB-07)."""

from fastapi import APIRouter, Depends, Request

from retrivex.auth.deps import current_user
from retrivex.config import Settings
from retrivex.errors import AppError, ErrorCode
from retrivex.providers.embeddings import catalogue, recommend
from retrivex.schemas.embeddings import (
    CompareOut,
    CompareRequest,
    EmbeddingModelList,
    EmbeddingModelOut,
    Recommendation,
    RecommendOut,
    RecommendRequest,
)

router = APIRouter(prefix="/embeddings", tags=["embeddings"], dependencies=[Depends(current_user)])


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def _entry(model_id: str, entries: dict[str, dict[str, object]]) -> dict[str, object] | None:
    return entries.get(catalogue.MODEL_ALIASES.get(model_id, model_id))


@router.get("/models", response_model=EmbeddingModelList)
async def list_models(request: Request) -> EmbeddingModelList:
    entries = catalogue.list_catalogue(_settings(request))
    return EmbeddingModelList(
        models=[EmbeddingModelOut.model_validate(e) for e in entries], total=len(entries)
    )


@router.get("/models/{model_id:path}", response_model=EmbeddingModelOut)
async def get_model(model_id: str, request: Request) -> EmbeddingModelOut:
    entries = {e["id"]: e for e in catalogue.list_catalogue(_settings(request))}
    entry = _entry(model_id, entries)
    if entry is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "Embedding model not found",
            details={"resource": "embedding_model", "id": model_id},
        )
    return EmbeddingModelOut.model_validate(entry)


@router.post("/recommend", response_model=RecommendOut)
async def recommend_models(body: RecommendRequest, request: Request) -> RecommendOut:
    """Models ranked by matching `best_for` tags, then quality tier. Unavailable ones are listed
    (flagged) so the ranking is explainable; `best_available` is the top one that can run now."""
    tags, known = recommend.tags_for(body.doc_type)
    ranked = recommend.rank(catalogue.list_catalogue(_settings(request)), tags)
    items = [
        Recommendation(
            model=EmbeddingModelOut.model_validate(s.entry),
            score=s.score,
            matched_tags=list(s.matched),
            available=bool(s.entry["available"]),
        )
        for s in ranked
    ]
    best = next((r.model.id for r in items if r.available), None)
    return RecommendOut(
        doc_type=body.doc_type,
        tags=list(tags),
        known_doc_type=known,
        recommendations=items,
        best_available=best,
    )


@router.post("/compare", response_model=CompareOut)
async def compare_models(body: CompareRequest, request: Request) -> CompareOut:
    """The requested entries in the requested order. Unknown ids are a 404 that lists them all."""
    entries = {e["id"]: e for e in catalogue.list_catalogue(_settings(request))}
    found: list[dict[str, object]] = []
    unknown: list[str] = []
    for model_id in body.model_ids:
        entry = _entry(model_id, entries)
        if entry is None:
            unknown.append(model_id)
        elif entry not in found:
            found.append(entry)
    if unknown:
        raise AppError(
            ErrorCode.NOT_FOUND,
            "Unknown embedding model(s): " + ", ".join(unknown),
            details={"resource": "embedding_model", "unknown_ids": unknown},
        )
    return CompareOut(models=[EmbeddingModelOut.model_validate(e) for e in found], total=len(found))
