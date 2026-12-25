"""Postgres `SearchBackend` (the product backend).

* Every statement is scoped by `chunks.project_id` and, for vectors, `model_id` + `dim`.
* Vector search orders by `e.embedding::vector(N) <=> <query>` with `e.dim = N`, the exact
  expression and predicate of the partial HNSW index for that dimension (D16). The query vector is
  a sub-select, so it is parsed once and not once per row.
* Up to `EXACT_SCAN_MAX_ROWS` chunks pass the project and the filters (and always for a dimension
  without an index, above 2000): an exact scan. The ranking is complete and ties are ordered by
  position, also at the cut-off.
* Above that the inner query is ordered by the distance alone, which the HNSW index can serve
  (PostgreSQL 16 cannot use it when a tie-break column follows), and ties are ordered outside it.
  HNSW is approximate: a chunk among the true top `k` can be missed, and a repeat of the query on
  an unchanged index gives the same answer. When the cut falls inside a tie among the fetched
  rows, or the index returns fewer rows than asked, the exact scan answers instead.
* Keyword search matches a chunk that has **any** of the query's terms (as BM25 does), ranked by
  `ts_rank_cd` on the generated `chunks.tsv`. The terms are the lexemes `to_tsvector('english', :q)`
  extracts, and the parts of punctuated tokens (`client.connect` also searches `client` and
  `connect`, as `tsv` indexes both). The query is read as plain text: quotes, `-`, `or`, `&` and
  stray punctuation are never operators, and a query with no lexeme (empty, stop words only)
  matches nothing.
* Equal scores are ordered by (`document_id`, `chunk_index`), not by the random chunk id.
* Metadata filters are WHERE conditions, so they apply before ranking. With HNSW, pgvector's
  iterative scan (0.8+) keeps scanning until enough rows pass the project, model and filters.
All values are bound parameters; only integers (dimension) are formatted into the SQL.
"""

from __future__ import annotations

import json
import math
import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import ARRAY, Uuid, bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from retrivex.db.models.chunk import INDEXED_DIMENSIONS
from retrivex.retrieval.base import (
    DAY_LENGTH,
    RetrievalFilters,
    RetrievedChunk,
    VectorShapeError,
    check_finite,
    date_bound,
    is_zero_vector,
)

# The creation time rendered like an ISO-8601 UTC string, so it compares with `metadata.date`.
_CREATED_ISO = "to_char(c.created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"')"
_EFFECTIVE_DATE = f"coalesce(c.metadata->>'date', c.metadata->>'created_at', {_CREATED_ISO})"
# The query's lexemes joined with OR, each quoted as a tsquery operand (NULL when there are none,
# which matches no row). The query itself is only ever a bound parameter.
_ANY_TERM_TSQUERY = (
    "SELECT CAST(string_agg("
    "'''' || replace(replace(lexeme, '\\', '\\\\'), '''', '''''') || '''', "
    "' | ') AS tsquery) AS tsq "
    "FROM unnest(tsvector_to_array(to_tsvector('english', CAST(:q AS text)) || "
    "to_tsvector('english', retrivex_compound_parts(CAST(:q AS text))))) AS lexeme"
)
_CHUNK_COLUMNS = (
    "c.id AS id, c.document_id AS document_id, c.text AS text, c.start_char AS start_char, "
    "c.end_char AS end_char, c.metadata AS meta, c.embed_text AS index_text, "
    "c.chunk_index AS chunk_index"
)


# Above this many candidate chunks the HNSW index is used; up to it the exact scan is fast
# (tens of milliseconds at 384 dimensions) and loses nothing.
EXACT_SCAN_MAX_ROWS = 10_000
# Candidates an HNSW pass keeps (pgvector's default is 40). The same for every `k`.
HNSW_EF_SEARCH = 200
# Rows the index query fetches beyond `k`, to see a tie that crosses the cut.
TIE_SLACK = 10


def _vector_literal(vector: Sequence[float]) -> str:
    return "[" + ",".join(repr(float(v)) for v in vector) + "]"


def _filter_sql(
    filters: RetrievalFilters | None, params: dict[str, Any]
) -> tuple[str, str, list[Any]]:
    """(extra JOINs, extra WHERE conditions, array bindparams) for the filters."""
    joins: list[str] = []
    conds: list[str] = []
    arrays: list[Any] = []
    if filters is None or filters.is_empty:
        return "", "", arrays
    if filters.document_ids:
        conds.append("c.document_id = ANY(:f_docs)")
        arrays.append(bindparam("f_docs", [*filters.document_ids], type_=ARRAY(Uuid(as_uuid=True))))
    if filters.file_type is not None:
        joins.append("JOIN documents d ON d.id = c.document_id")
        conds.append("d.file_type = :f_file_type")
        params["f_file_type"] = filters.file_type
    if filters.metadata:
        conds.append("c.metadata @> CAST(:f_meta AS jsonb)")
        params["f_meta"] = json.dumps(filters.metadata)
    if filters.min_chunk_size is not None:
        conds.append("char_length(c.text) >= :f_min")
        params["f_min"] = filters.min_chunk_size
    if filters.date_after is not None:
        conds.append(f"{_EFFECTIVE_DATE} >= :f_after")
        params["f_after"] = date_bound(filters.date_after)
    if filters.date_before is not None:
        before = date_bound(filters.date_before)
        # a day covers every time on it
        day = len(before) == DAY_LENGTH
        stored = f"left({_EFFECTIVE_DATE}, {DAY_LENGTH})" if day else _EFFECTIVE_DATE
        conds.append(f"{stored} <= :f_before")
        params["f_before"] = before
    where = "".join(f" AND {cond}" for cond in conds)
    return " ".join(joins), where, arrays


def _meta(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        value = json.loads(value)
    return dict(value) if isinstance(value, dict) else {}


def _record(row: Any, score: float, scores: dict[str, float]) -> RetrievedChunk:
    return RetrievedChunk(
        chunk_id=row.id,
        document_id=row.document_id,
        text=row.text,
        start_char=row.start_char,
        end_char=row.end_char,
        metadata=_meta(row.meta),
        score=score,
        scores=scores,
        index_text=row.index_text,
        position=(row.document_id, row.chunk_index),
    )


async def supports_iterative_scan(session: AsyncSession) -> bool:
    """Whether this pgvector (0.8 or newer) can keep scanning an HNSW index."""
    version = (
        await session.execute(text("SELECT extversion FROM pg_extension WHERE extname = 'vector'"))
    ).scalar_one_or_none()
    parts = [int(p) for p in (version or "0").split(".")[:2] if p.isdigit()]
    return tuple(parts) >= (0, 8)


async def enable_iterative_scan(session: AsyncSession, supported: bool | None = None) -> bool:
    """Make HNSW scans in this transaction go on until the filters (project, model, metadata) are
    satisfied. Returns whether pgvector supports it, to be passed back in to skip the lookup."""
    if supported is None:
        supported = await supports_iterative_scan(session)
    if supported:
        await session.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
    return supported


class PgSearchBackend:
    """A `SearchBackend` over one project's chunks and one embedding model's vectors."""

    def __init__(
        self, session: AsyncSession, project_id: uuid.UUID, model_id: str, dim: int
    ) -> None:
        self.session = session
        self.project_id = project_id
        self.model_id = model_id
        self.dim = int(dim)
        self._iterative_scan: bool | None = None

    async def _enable_iterative_scan(self) -> None:
        self._iterative_scan = await enable_iterative_scan(self.session, self._iterative_scan)

    async def vector_search(
        self,
        vector: Sequence[float],
        k: int,
        filters: RetrievalFilters | None = None,
        *,
        with_vectors: bool = False,
    ) -> list[RetrievedChunk]:
        hits, _ = await self.nearest(vector, k, filters, with_vectors=with_vectors)
        return hits

    async def nearest(
        self,
        vector: Sequence[float],
        k: int,
        filters: RetrievalFilters | None = None,
        *,
        with_vectors: bool = False,
        report_index: bool = False,
    ) -> tuple[list[RetrievedChunk], bool]:
        """`vector_search`, and whether the HNSW index served it. That is only looked up (from
        the query plan) with `report_index`; without it the second value is False."""
        if k < 1:
            return [], False
        if len(vector) != self.dim:
            raise VectorShapeError(len(vector), self.dim)
        check_finite(vector)
        if is_zero_vector(vector):
            return [], False
        n = self.dim
        params: dict[str, Any] = {
            "q": _vector_literal(vector),
            "p": self.project_id,
            "m": self.model_id,
        }
        joins, where, arrays = _filter_sql(filters, params)
        column = f"e.embedding::vector({n})"
        query = f"(SELECT CAST(CAST(:q AS text) AS vector({n})))"
        source = (
            f"FROM chunk_embeddings e JOIN chunks c ON c.id = e.chunk_id {joins} "
            f"WHERE c.project_id = :p AND e.model_id = :m AND e.dim = {n}{where}"
        )
        await self._enable_iterative_scan()
        rows = None
        used_index = False
        if await self._is_large(joins, where, arrays, params):
            fetch = k + TIE_SLACK
            extra = f", ({column})::text AS emb" if with_vectors else ""
            vectors_join = (
                "JOIN chunk_embeddings e ON e.chunk_id = c.id AND e.model_id = :m "
                if with_vectors
                else ""
            )
            sql = (
                "WITH nearest AS MATERIALIZED ("
                f"SELECT c.id AS chunk_id, {column} <=> {query} AS distance {source} "
                f"ORDER BY {column} <=> {query} LIMIT :fetch) "
                f"SELECT {_CHUNK_COLUMNS}, 1 - x.distance AS score, x.distance AS distance{extra} "
                f"FROM nearest x JOIN chunks c ON c.id = x.chunk_id {vectors_join}"
                "ORDER BY x.distance, c.document_id, c.chunk_index, c.id"
            )
            found, used_index = await self._index_scan(
                sql, arrays, {**params, "fetch": fetch}, report_index
            )
            cut_in_a_tie = len(found) > k and found[k - 1].distance == found[k].distance
            if len(found) == fetch and not cut_in_a_tie:
                rows = found[:k]
        if rows is None:
            used_index = False
            extra = f", ({column})::text AS emb" if with_vectors else ""
            sql = (
                f"SELECT {_CHUNK_COLUMNS}, 1 - ({column} <=> {query}) AS score{extra} {source} "
                f"ORDER BY {column} <=> {query}, c.document_id, c.chunk_index, c.id LIMIT :k"
            )
            statement = text(sql).bindparams(*arrays)
            rows = (await self.session.execute(statement, {**params, "k": k})).all()
        out: list[RetrievedChunk] = []
        for row in rows:
            score = float(row.score)
            if not math.isfinite(score):  # a stored zero vector has an undefined cosine
                continue
            hit = _record(row, score, {"vector": score})
            if with_vectors:
                hit = hit.with_(vector=tuple(json.loads(row.emb)))
            out.append(hit)
        return out, used_index

    async def _is_large(
        self, joins: str, where: str, arrays: list[Any], params: dict[str, Any]
    ) -> bool:
        """Whether more than `EXACT_SCAN_MAX_ROWS` chunks pass the project and the filters, at a
        dimension that has an index. Counts no further than that."""
        if self.dim not in INDEXED_DIMENSIONS:
            return False
        statement = text(
            f"SELECT count(*) FROM (SELECT 1 FROM chunks c {joins} "
            f"WHERE c.project_id = :p{where} LIMIT :cap) capped"
        ).bindparams(*arrays)
        cap = EXACT_SCAN_MAX_ROWS + 1
        count = (await self.session.execute(statement, {**params, "cap": cap})).scalar_one()
        return int(count) >= cap

    async def _index_scan(
        self, sql: str, arrays: list[Any], params: dict[str, Any], report_index: bool
    ) -> tuple[Sequence[Any], bool]:
        """Run the distance-ordered query. `relaxed_order` finds more of the true neighbours than
        `strict_order` (the rows are re-ordered outside it). The plan is made for these values, so
        that EXPLAIN shows the plan that runs."""
        if self._iterative_scan:
            await self.session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
        await self.session.execute(text(f"SET LOCAL hnsw.ef_search = {int(HNSW_EF_SEARCH)}"))
        await self.session.execute(text("SET LOCAL plan_cache_mode = force_custom_plan"))
        used_index = False
        if report_index:
            explain = text(f"EXPLAIN (FORMAT JSON) {sql}").bindparams(*arrays)
            plan = (await self.session.execute(explain, params)).scalar_one()
            used_index = f"ix_chunk_embeddings_hnsw_{self.dim}" in str(plan)
        rows = (await self.session.execute(text(sql).bindparams(*arrays), params)).all()
        await self.session.execute(text("SET LOCAL plan_cache_mode TO DEFAULT"))
        return rows, used_index

    async def keyword_search(
        self, query: str, k: int, filters: RetrievalFilters | None = None
    ) -> list[RetrievedChunk]:
        if k < 1 or not query.strip():
            return []
        params: dict[str, Any] = {"q": query, "p": self.project_id, "k": k}
        joins, where, arrays = _filter_sql(filters, params)
        sql = (
            f"WITH q AS ({_ANY_TERM_TSQUERY}) "
            f"SELECT {_CHUNK_COLUMNS}, ts_rank_cd(c.tsv, q.tsq) AS score "
            f"FROM chunks c CROSS JOIN q {joins} "
            f"WHERE c.project_id = :p AND c.tsv @@ q.tsq{where} "
            "ORDER BY score DESC, c.document_id, c.chunk_index, c.id LIMIT :k"
        )
        rows = (await self.session.execute(text(sql).bindparams(*arrays), params)).all()
        return [_record(row, float(row.score), {"keyword": float(row.score)}) for row in rows]

    async def get_chunks(self, ids: Sequence[uuid.UUID]) -> list[RetrievedChunk]:
        if not ids:
            return []
        statement = text(
            f"SELECT {_CHUNK_COLUMNS} FROM chunks c WHERE c.project_id = :p AND c.id = ANY(:ids)"
        ).bindparams(bindparam("ids", [*ids], type_=ARRAY(Uuid(as_uuid=True))))
        rows = (await self.session.execute(statement, {"p": self.project_id})).all()
        by_id = {row.id: _record(row, 0.0, {}) for row in rows}
        return [by_id[i] for i in ids if i in by_id]

    async def neighbors(self, chunk_id: uuid.UUID, before: int, after: int) -> list[RetrievedChunk]:
        sql = (
            f"SELECT {_CHUNK_COLUMNS} FROM chunks c "
            "JOIN chunks a ON a.id = :id AND a.project_id = :p AND a.document_id = c.document_id "
            "WHERE c.project_id = :p AND c.id <> a.id "
            "AND c.chunk_index BETWEEN a.chunk_index - :before AND a.chunk_index + :after "
            "ORDER BY c.chunk_index, c.id"
        )
        params = {
            "id": chunk_id,
            "p": self.project_id,
            "before": max(before, 0),
            "after": max(after, 0),
        }
        rows = (await self.session.execute(text(sql), params)).all()
        return [_record(row, 0.0, {}) for row in rows]

    async def document_texts(self, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, str]:
        if not ids:
            return {}
        statement = text(
            "SELECT d.id AS id, d.extracted_text AS body FROM documents d "
            "WHERE d.project_id = :p AND d.id = ANY(:ids) AND d.extracted_text IS NOT NULL"
        ).bindparams(bindparam("ids", [*ids], type_=ARRAY(Uuid(as_uuid=True))))
        rows = (await self.session.execute(statement, {"p": self.project_id})).all()
        return {row.id: row.body for row in rows}
