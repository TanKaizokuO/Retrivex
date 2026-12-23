"""Strategy guide endpoints (F-GDE-01 .. F-GDE-04). Public, read-only, no model calls (D1)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from retrivex.errors import AppError, ErrorCode
from retrivex.guide import service
from retrivex.recommend import vocabulary
from retrivex.schemas.common import Page

router = APIRouter(prefix="/guide", tags=["guide"])
service.load()  # bad catalogue data stops the app at startup, not on the first request


class StrategiesOut(BaseModel):
    items: list[service.StrategyOut]


class DecisionTreeOut(BaseModel):
    category: service.Category
    tree: dict[str, Any]  # {question, options: [{answer, next}]} down to {leaf, reason, ...}


def _guide(request: Request) -> service.Guide:
    return service.Guide(vocabulary.build(request.app.state.settings))


GuideDep = Annotated[service.Guide, Depends(_guide)]


def _unknown(ref: str) -> AppError:
    return AppError(
        ErrorCode.NOT_FOUND, "Unknown strategy", details={"resource": "strategy", "id": ref}
    )


@router.get("/strategies", response_model=Page[service.StrategyOut])
async def strategies(
    guide: GuideDep,
    category: str | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    complexity: service.Complexity | None = None,
    latency: service.Latency | None = None,
    cost: service.Cost | None = None,
    accuracy_tier: service.Accuracy | None = None,
    requires_llm: bool | None = None,
    requires_gpu: bool | None = None,
    page: Annotated[int, Query(ge=1)] = 1,
    per_page: Annotated[int, Query(ge=1, le=100)] = 100,
) -> Page[service.StrategyOut]:
    """The catalogue, narrowed by category, text search and attribute filters (all combined).
    An unknown category is 404."""
    if category is not None and category not in service.CATEGORIES:
        raise AppError(ErrorCode.NOT_FOUND, "Unknown category", details={"category": category})
    found = guide.search(
        category=category,
        q=q,
        complexity=complexity,
        latency=latency,
        cost=cost,
        accuracy_tier=accuracy_tier,
        requires_llm=requires_llm,
        requires_gpu=requires_gpu,
    )
    start = (page - 1) * per_page
    return Page(
        items=found[start : start + per_page], total=len(found), page=page, per_page=per_page
    )


@router.get("/strategies/{strategy_id}", response_model=service.StrategyOut)
async def strategy(
    strategy_id: str, guide: GuideDep, category: str | None = None
) -> service.StrategyOut:
    """One entry, by id or alias. `category` picks between ids that exist in two categories."""
    entry = guide.get(strategy_id, category)
    if entry is None:
        raise _unknown(strategy_id)
    return entry


@router.get("/strategies/{strategy_id}/pairs", response_model=StrategiesOut)
async def pairs(strategy_id: str, guide: GuideDep, category: str | None = None) -> StrategiesOut:
    """The entries listed in the strategy's `pairs_with`."""
    found = guide.pairs(strategy_id, category)
    if found is None:
        raise _unknown(strategy_id)
    return StrategiesOut(items=found)


@router.get("/compare", response_model=StrategiesOut)
async def compare(
    guide: GuideDep,
    ids: Annotated[str, Query(max_length=300, description="2 or 3 ids, comma separated")],
    category: str | None = None,
) -> StrategiesOut:
    """Entries side by side. Not 2 or 3 different ids is 400; an unknown id is 404."""
    refs = [part.strip() for part in ids.split(",") if part.strip()]
    wrong_count = AppError(
        ErrorCode.BAD_REQUEST,
        f"Compare takes {service.MIN_COMPARE} to {service.MAX_COMPARE} different strategies",
    )
    if not service.MIN_COMPARE <= len(refs) <= service.MAX_COMPARE:
        raise wrong_count
    items: list[service.StrategyOut] = []
    for ref in refs:
        entry = guide.get(ref, category)
        if entry is None:
            raise _unknown(ref)
        items.append(entry)
    if len({(e.category, e.id) for e in items}) != len(items):
        raise wrong_count
    return StrategiesOut(items=items)


@router.get("/decision-tree/{category}", response_model=DecisionTreeOut)
async def decision_tree(category: str, guide: GuideDep) -> DecisionTreeOut:
    """How to choose a method within a category. Another category value is 400."""
    tree = guide.tree(category)
    if tree is None:
        raise AppError(
            ErrorCode.BAD_REQUEST,
            f"category must be one of {', '.join(service.CATEGORIES)}",
            details={"category": category},
        )
    return DecisionTreeOut.model_validate({"category": category, "tree": tree})
