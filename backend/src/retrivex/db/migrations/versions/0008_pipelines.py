"""Pipelines, their versions, runs and execution logs (P24).

Revision ID: 0008
Revises: 0007
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _jsonb(name: str, default: str | None, *, nullable: bool = False) -> sa.Column[Any]:
    return sa.Column(
        name,
        postgresql.JSONB(astext_type=sa.Text()),
        server_default=None if default is None else sa.text(default),
        nullable=nullable,
    )


def _id(name: str = "id", *, nullable: bool = False) -> sa.Column[Any]:
    return sa.Column(name, sa.Uuid(), nullable=nullable)


def _created(name: str = "created_at") -> sa.Column[Any]:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _fk(table: str, column: str, target: str, ondelete: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column],
        [f"{target}.id"],
        name=op.f(f"fk_{table}_{column}_{target}"),
        ondelete=ondelete,
    )


def upgrade() -> None:
    op.create_table(
        "pipelines",
        _id(),
        _id("owner_id"),
        _id("project_id", nullable=True),
        _id("preset_id", nullable=True),  # the foreign key comes with the presets table (0009)
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="draft", nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        _jsonb("nodes", "'[]'::jsonb"),
        _jsonb("edges", "'[]'::jsonb"),
        _jsonb("settings", "'{}'::jsonb"),
        _created(),
        _created("updated_at"),
        sa.CheckConstraint(
            "status IN ('draft', 'running', 'completed', 'failed')",
            name=op.f("ck_pipelines_status_values"),
        ),
        _fk("pipelines", "owner_id", "users", "CASCADE"),
        _fk("pipelines", "project_id", "projects", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pipelines")),
    )
    op.create_index(op.f("ix_pipelines_project_id"), "pipelines", ["project_id"])
    op.create_index(
        "ix_pipelines_owner_id_updated_at",
        "pipelines",
        ["owner_id", sa.text("updated_at DESC")],
    )

    op.create_table(
        "pipeline_versions",
        _id(),
        _id("pipeline_id"),
        sa.Column("version_number", sa.Integer(), nullable=False),
        _jsonb("config", None),
        _created(),
        _fk("pipeline_versions", "pipeline_id", "pipelines", "CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pipeline_versions")),
        sa.UniqueConstraint(
            "pipeline_id", "version_number", name="uq_pipeline_versions_pipeline_id_version_number"
        ),
    )

    op.create_table(
        "pipeline_runs",
        _id(),
        _id("owner_id"),
        _id("pipeline_id"),
        _id("pipeline_version_id"),
        _id("project_id", nullable=True),
        _id("job_id", nullable=True),
        sa.Column("mode", sa.String(length=10), server_default="full", nullable=False),
        sa.Column("target_node_id", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
        _jsonb("input", "'{}'::jsonb"),
        _jsonb("node_states", "'{}'::jsonb"),
        _jsonb("checkpoints", "'{}'::jsonb"),
        _jsonb("output", None, nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("resumes", sa.Integer(), server_default="0", nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        _created(),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed', 'cancelled')",
            name=op.f("ck_pipeline_runs_status_values"),
        ),
        _fk("pipeline_runs", "owner_id", "users", "CASCADE"),
        _fk("pipeline_runs", "pipeline_id", "pipelines", "CASCADE"),
        _fk("pipeline_runs", "pipeline_version_id", "pipeline_versions", "CASCADE"),
        _fk("pipeline_runs", "project_id", "projects", "SET NULL"),
        _fk("pipeline_runs", "job_id", "jobs", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pipeline_runs")),
    )
    op.create_index(op.f("ix_pipeline_runs_project_id"), "pipeline_runs", ["project_id"])
    op.create_index(
        "ix_pipeline_runs_pipeline_id_created_at",
        "pipeline_runs",
        ["pipeline_id", sa.text("created_at DESC")],
    )

    op.create_table(
        "execution_logs",
        _id(),
        _id("pipeline_id"),
        _id("pipeline_version_id", nullable=True),
        _id("run_id", nullable=True),
        sa.Column("node_id", sa.String(length=255), nullable=True),
        sa.Column("node_type", sa.String(length=50), nullable=True),
        sa.Column("level", sa.String(length=20), server_default="info", nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        _jsonb("details", "'{}'::jsonb"),
        _created(),
        _fk("execution_logs", "pipeline_id", "pipelines", "CASCADE"),
        _fk("execution_logs", "pipeline_version_id", "pipeline_versions", "SET NULL"),
        _fk("execution_logs", "run_id", "pipeline_runs", "CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_execution_logs")),
    )
    op.create_index(op.f("ix_execution_logs_pipeline_id"), "execution_logs", ["pipeline_id"])
    op.create_index(op.f("ix_execution_logs_run_id"), "execution_logs", ["run_id"])
    op.create_index(op.f("ix_execution_logs_created_at"), "execution_logs", ["created_at"])


def downgrade() -> None:
    # A table's indexes and constraints go with it.
    op.drop_table("execution_logs")
    op.drop_table("pipeline_runs")
    op.drop_table("pipeline_versions")
    op.drop_table("pipelines")
