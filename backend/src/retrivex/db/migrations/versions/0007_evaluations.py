"""Evaluation and benchmark runs with per-item results (P18).

Revision ID: 0007
Revises: 0006
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _jsonb(name: str, default: str, *, nullable: bool = False) -> sa.Column[Any]:
    return sa.Column(
        name,
        postgresql.JSONB(astext_type=sa.Text()),
        server_default=None if nullable else sa.text(default),
        nullable=nullable,
    )


def upgrade() -> None:
    op.create_table(
        "evaluations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("dataset_id", sa.Uuid(), nullable=True),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(length=255), nullable=True),
        sa.Column("kind", sa.String(length=20), server_default="evaluation", nullable=False),
        sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
        _jsonb("config", "'{}'::jsonb"),
        _jsonb("comparison_config", "", nullable=True),
        _jsonb("aggregate_scores", "'{}'::jsonb"),
        _jsonb("comparison_scores", "", nullable=True),
        _jsonb("summary", "'{}'::jsonb"),
        _jsonb("benchmark_results", "", nullable=True),
        sa.Column("progress", sa.Integer(), server_default="0", nullable=False),
        sa.Column("total_queries", sa.Integer(), server_default="0", nullable=False),
        sa.Column("completed_queries", sa.Integer(), server_default="0", nullable=False),
        sa.Column("total_latency_ms", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("total_cost_usd", sa.Numeric(10, 6), server_default="0", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "kind IN ('evaluation', 'benchmark')", name=op.f("ck_evaluations_kind_values")
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed')",
            name=op.f("ck_evaluations_status_values"),
        ),
        sa.CheckConstraint(
            "progress BETWEEN 0 AND 100", name=op.f("ck_evaluations_progress_range")
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_evaluations_owner_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_evaluations_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["dataset_id"],
            ["test_datasets.id"],
            name=op.f("fk_evaluations_dataset_id_test_datasets"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"], ["jobs.id"], name=op.f("fk_evaluations_job_id_jobs"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluations")),
    )
    op.create_index(op.f("ix_evaluations_status"), "evaluations", ["status"])
    op.create_index(
        "ix_evaluations_owner_id_created_at",
        "evaluations",
        ["owner_id", sa.text("created_at DESC")],
    )
    op.create_index("ix_evaluations_project_id_kind", "evaluations", ["project_id", "kind"])

    op.create_table(
        "evaluation_results",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("evaluation_id", sa.Uuid(), nullable=False),
        sa.Column("side", sa.String(length=20), server_default="primary", nullable=False),
        sa.Column("item_id", sa.String(length=100), nullable=False),
        sa.Column("status", sa.String(length=10), server_default="ok", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("query", sa.Text(), nullable=False),
        sa.Column("expected_answer", sa.Text(), nullable=True),
        _jsonb("retrieved_chunk_ids", "'[]'::jsonb"),
        _jsonb("relevant_ranks", "'[]'::jsonb"),
        sa.Column("generated_answer", sa.Text(), nullable=True),
        _jsonb("scores", "'{}'::jsonb"),
        _jsonb("metrics", "'{}'::jsonb"),
        _jsonb("providers", "'{}'::jsonb"),
        sa.Column("latency_ms", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cost_usd", sa.Numeric(10, 6), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "side IN ('primary', 'comparison')", name=op.f("ck_evaluation_results_side_values")
        ),
        sa.CheckConstraint(
            "status IN ('ok', 'error')", name=op.f("ck_evaluation_results_status_values")
        ),
        sa.ForeignKeyConstraint(
            ["evaluation_id"],
            ["evaluations.id"],
            name=op.f("fk_evaluation_results_evaluation_id_evaluations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_results")),
    )
    op.create_index(
        "ix_evaluation_results_evaluation_id_created_at",
        "evaluation_results",
        ["evaluation_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_evaluation_results_evaluation_id_created_at", table_name="evaluation_results")
    op.drop_table("evaluation_results")
    op.drop_index("ix_evaluations_project_id_kind", table_name="evaluations")
    op.drop_index("ix_evaluations_owner_id_created_at", table_name="evaluations")
    op.drop_index(op.f("ix_evaluations_status"), table_name="evaluations")
    op.drop_table("evaluations")
