"""Shared response shapes."""

from pydantic import BaseModel


class Page[T](BaseModel):
    """Pagination envelope: `{items, total, page, per_page}`."""

    items: list[T]
    total: int
    page: int
    per_page: int


class MessageOut(BaseModel):
    message: str
