"""Shared response shapes and request literals."""

from typing import Literal

from pydantic import BaseModel

Priority = Literal["accuracy", "speed", "cost"]
Budget = Literal["free", "low", "moderate", "high", "unlimited"]


class Page[T](BaseModel):
    """Pagination envelope: `{items, total, page, per_page}`."""

    items: list[T]
    total: int
    page: int
    per_page: int


class MessageOut(BaseModel):
    message: str
