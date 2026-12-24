"""Index the parts of punctuated tokens (review B1-5).

Postgres reads `client.connect`, `config.py` or `a/b/c.txt` as one token, so "connect" did not find
them. `chunks.tsv` now also indexes a copy of just those tokens with the punctuation split. A text
without any has the same `tsv` as before. Adding the generated column rewrites the table.

Revision ID: 0009
Revises: 0008
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BODY = "coalesce(embed_text, text)"
_BEFORE = f"to_tsvector('english', {_BODY})"
_AFTER = f"{_BEFORE} || to_tsvector('english', retrivex_compound_parts({_BODY}))"

# Runs of word characters joined by `. / @ \ -` that hold at least one of `. / @ \` (hyphenated
# words are already split by Postgres) and a letter (so `3.5` stays one number), split apart.
_FUNCTION = r"""
CREATE FUNCTION retrivex_compound_parts(value text) RETURNS text
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $body$
    SELECT coalesce(
        string_agg(regexp_replace(m.parts[1], '[^[:alnum:]]+', ' ', 'g'), ' ' ORDER BY m.n), '')
    FROM regexp_matches(value, '\m([[:alnum:]_]+(?:[./@\\-]+[[:alnum:]_]+)+)', 'g')
        WITH ORDINALITY AS m(parts, n)
    WHERE m.parts[1] ~ '[./@\\]' AND m.parts[1] ~ '[[:alpha:]]'
$body$
"""


def _replace_tsv(expression: str) -> None:
    op.drop_index("ix_chunks_tsv", table_name="chunks")
    op.drop_column("chunks", "tsv")
    op.execute(
        f"ALTER TABLE chunks ADD COLUMN tsv tsvector GENERATED ALWAYS AS ({expression}) STORED"
    )
    op.create_index("ix_chunks_tsv", "chunks", ["tsv"], postgresql_using="gin")


def upgrade() -> None:
    op.execute(_FUNCTION)
    _replace_tsv(_AFTER)


def downgrade() -> None:
    _replace_tsv(_BEFORE)
    op.execute("DROP FUNCTION retrivex_compound_parts(text)")
