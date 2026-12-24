"""Pipeline presets (F-PRE-01, P26). A builtin has a `builtin_key` and no owner."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from retrivex.db.base import Base
from retrivex.db.models.user import utcnow


def _list_column() -> Mapped[list[str]]:
    return mapped_column(JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb"))


def _dict_column() -> Mapped[dict[str, Any]]:
    return mapped_column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))


class Preset(Base):
    __tablename__ = "presets"
    __table_args__ = (
        CheckConstraint(
            "category IN ('qa', 'search', 'analysis', 'chatbot')", name="category_values"
        ),
        CheckConstraint(
            "(builtin_key IS NULL) = (builtin_version IS NULL)", name="builtin_version_with_key"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    builtin_key: Mapped[str | None] = mapped_column(String(50), nullable=True, unique=True)
    builtin_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    edited: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    category: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    use_cases: Mapped[list[str]] = _list_column()
    document_types: Mapped[list[str]] = _list_column()
    tags: Mapped[list[str]] = _list_column()
    limitations: Mapped[list[str]] = _list_column()
    configuration: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    recommended: Mapped[dict[str, Any]] = _dict_column()
    expected_metrics: Mapped[dict[str, Any]] = _dict_column()
    thumbnail_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_public: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
        server_default=func.now(),
    )
