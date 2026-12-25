"""Indexes on the foreign keys to pipeline versions, and no document text left behind by runs.

Without the indexes, deleting a pipeline scanned the run and log tables once per version. Existing
rows are cleaned as runs now leave them: no checkpoint on a completed run, and no text of a deleted
project in its runs or `pipeline.execute` results. The downgrade drops the indexes; the cleared
text does not come back.

Revision ID: 0011
Revises: 0010
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("pipeline_runs", "execution_logs")


def upgrade() -> None:
    for table in _TABLES:
        op.create_index(
            op.f(f"ix_{table}_pipeline_version_id"), table, ["pipeline_version_id"], unique=False
        )
    op.execute(
        "UPDATE pipeline_runs SET checkpoints = '{}'::jsonb "
        "WHERE status = 'completed' AND checkpoints <> '{}'::jsonb"
    )
    # a run without a project is a run whose project was deleted
    op.execute("""
        UPDATE pipeline_runs SET
            checkpoints = '{}'::jsonb,
            node_states = coalesce(
                (SELECT jsonb_object_agg(s.key, s.value || '{"output": null}'::jsonb)
                 FROM jsonb_each(node_states) AS s),
                '{}'::jsonb),
            output = CASE WHEN jsonb_typeof(output -> 'answers') = 'array' THEN jsonb_set(
                output, '{answers}', coalesce(
                    (SELECT jsonb_agg(
                         a.value || '{"text": "", "citations": []}'::jsonb ORDER BY a.n)
                     FROM jsonb_array_elements(output -> 'answers')
                     WITH ORDINALITY AS a(value, n)),
                    '[]'::jsonb))
                ELSE output END
        WHERE project_id IS NULL
    """)
    op.execute(
        "UPDATE jobs SET result = NULL WHERE kind = 'pipeline.execute' AND result IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM projects p WHERE p.id::text = jobs.payload ->> 'project_id')"
    )


def downgrade() -> None:
    for table in _TABLES:
        op.drop_index(op.f(f"ix_{table}_pipeline_version_id"), table_name=table)
