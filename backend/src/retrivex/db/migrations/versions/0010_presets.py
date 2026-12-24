"""Pipeline presets, and the foreign key of `pipelines.preset_id` (P26).

No preset existed before, so a stored `preset_id` points at nothing and is cleared first.

Revision ID: 0010
Revises: 0009
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FK = "fk_pipelines_preset_id_presets"


def _jsonb(name: str, default: str | None) -> sa.Column[Any]:
    return sa.Column(
        name,
        postgresql.JSONB(astext_type=sa.Text()),
        server_default=None if default is None else sa.text(default),
        nullable=False,
    )


def _timestamp(name: str) -> sa.Column[Any]:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "presets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=True),
        sa.Column("builtin_key", sa.String(length=50), nullable=True),
        sa.Column("builtin_version", sa.Integer(), nullable=True),
        sa.Column("edited", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("category", sa.String(length=50), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        _jsonb("use_cases", "'[]'::jsonb"),
        _jsonb("document_types", "'[]'::jsonb"),
        _jsonb("tags", "'[]'::jsonb"),
        _jsonb("limitations", "'[]'::jsonb"),
        _jsonb("configuration", None),
        _jsonb("recommended", "'{}'::jsonb"),
        _jsonb("expected_metrics", "'{}'::jsonb"),
        sa.Column("thumbnail_url", sa.String(length=255), nullable=True),
        sa.Column("is_public", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.CheckConstraint(
            "category IN ('qa', 'search', 'analysis', 'chatbot')",
            name=op.f("ck_presets_category_values"),
        ),
        sa.CheckConstraint(
            "(builtin_key IS NULL) = (builtin_version IS NULL)",
            name=op.f("ck_presets_builtin_version_with_key"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_presets_owner_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_presets")),
        sa.UniqueConstraint("builtin_key", name=op.f("uq_presets_builtin_key")),
    )
    op.create_index(op.f("ix_presets_category"), "presets", ["category"])

    op.execute(
        "UPDATE pipelines SET preset_id = NULL "
        "WHERE preset_id IS NOT NULL AND preset_id NOT IN (SELECT id FROM presets)"
    )
    op.create_foreign_key(_FK, "pipelines", "presets", ["preset_id"], ["id"], ondelete="SET NULL")


def downgrade() -> None:
    op.drop_constraint(_FK, "pipelines", type_="foreignkey")
    op.drop_table("presets")  # its index and constraints go with it
