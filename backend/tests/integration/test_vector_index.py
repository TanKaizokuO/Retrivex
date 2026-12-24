"""Vector search and the partial HNSW indexes on Postgres (round R6c).

Small projects are ranked exactly; above `EXACT_SCAN_MAX_ROWS` the inner query is ordered by the
distance alone, so that the index can serve it, and ties are settled outside it.

covers: F-RET-01, F-CHK-15
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import numpy as np
import pytest
from sqlalchemy import event, insert, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from retrivex.db.models.chunk import Chunk, ChunkEmbedding
from retrivex.db.models.document import Document
from retrivex.db.models.project import Project
from retrivex.db.models.user import User
from retrivex.retrieval import pg_backend
from retrivex.retrieval.base import RetrievalFilters
from retrivex.retrieval.pg_backend import PgSearchBackend
from retrivex.services import embedding_service

DIM = 384
MODEL_ID = "retrivex-hash-384"
INDEX = f"ix_chunk_embeddings_hnsw_{DIM}"
PROJECT = uuid.UUID(int=0xA0)
OTHER = uuid.UUID(int=0xB0)


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(database_url)
    yield engine
    await engine.dispose()


@pytest.fixture
async def session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        yield s


def _unit(rows: np.ndarray) -> np.ndarray:
    return rows / np.linalg.norm(rows, axis=1)[:, None]


def _clustered(n: int, seed: int) -> np.ndarray:
    """Vectors around 30 directions, closer to real embeddings than uniform noise."""
    rng = np.random.default_rng(seed)
    centres = rng.standard_normal((30, DIM))
    return _unit(centres[rng.integers(0, 30, n)] + 0.6 * rng.standard_normal((n, DIM)))


async def _load(
    session: AsyncSession, projects: dict[uuid.UUID, Sequence[np.ndarray]]
) -> dict[uuid.UUID, list[uuid.UUID]]:
    """One chunk per vector, in two documents per project (the first document sorts first).
    Chunk ids fall as the position rises, so id order is never position order. Returns the chunk
    ids of each project in position order."""
    owner = User(email="index@example.com", password_hash="x")
    session.add(owner)
    await session.flush()
    out: dict[uuid.UUID, list[uuid.UUID]] = {}
    number = 1_000_000
    for project_id, vectors in projects.items():
        session.add(Project(id=project_id, owner_id=owner.id, name=f"p-{project_id.int}"))
        await session.flush()
        documents = [uuid.UUID(int=project_id.int * 100 + i) for i in (1, 2)]
        for document_id in documents:
            session.add(
                Document(
                    id=document_id,
                    owner_id=owner.id,
                    project_id=project_id,
                    filename="f.txt",
                    original_filename="f.txt",
                    file_path=f"k/{document_id}",
                    file_type="txt",
                    status="ready",
                )
            )
        await session.flush()
        half = (len(vectors) + 1) // 2
        chunks, embeddings = [], []
        for i, vector in enumerate(vectors):
            number -= 1
            chunk_id = uuid.UUID(int=number)
            out.setdefault(project_id, []).append(chunk_id)
            chunks.append(
                {
                    "id": chunk_id,
                    "document_id": documents[i // half],
                    "project_id": project_id,
                    "chunk_index": i % half,
                    "text": "word",
                    "start_char": 0,
                    "end_char": 4,
                    "chunking_method": "fixed",
                    "chunk_size": 512,
                    "chunk_overlap": 0,
                    "config_hash": "h",
                    "chunk_metadata": {"even": i % 2 == 0},
                }
            )
            embeddings.append(
                {
                    "chunk_id": chunk_id,
                    "model_id": MODEL_ID,
                    "dim": DIM,
                    "provider": "hash",
                    "embedding": vector.tolist(),
                }
            )
        for start in range(0, len(chunks), 1000):
            await session.execute(insert(Chunk), chunks[start : start + 1000])
            await session.execute(insert(ChunkEmbedding), embeddings[start : start + 1000])
    await session.commit()
    await session.execute(text("ANALYZE chunks, chunk_embeddings, documents"))
    await session.commit()
    return out


def _use_index_from(monkeypatch: pytest.MonkeyPatch, rows: int) -> None:
    monkeypatch.setattr(pg_backend, "EXACT_SCAN_MAX_ROWS", rows, raising=False)


@contextmanager
def _statements(engine: AsyncEngine) -> Iterator[list[tuple[str, Any]]]:
    """Every nearest-neighbour statement sent meanwhile, with its parameters."""
    sent: list[tuple[str, Any]] = []

    def record(conn: Any, cursor: Any, statement: str, parameters: Any, *rest: Any) -> None:
        if "<=>" in statement and not statement.startswith("EXPLAIN"):
            sent.append((statement, parameters))

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        yield sent
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)


async def _plans(
    engine: AsyncEngine, session: AsyncSession, backend: PgSearchBackend, vector: list[float]
) -> list[str]:
    """EXPLAIN of every nearest-neighbour statement `vector_search` sends."""
    with _statements(engine) as sent:
        await backend.vector_search(vector, 5)
    connection = await session.connection()
    plans = []
    for statement, parameters in sent:
        rows = await connection.exec_driver_sql("EXPLAIN " + statement, parameters)
        plans.append("\n".join(row[0] for row in rows))
    return plans


async def _no_other_ordered_path(session: AsyncSession) -> None:
    """On tables this small the planner would rather sort; leave it the index."""
    for setting in ("enable_seqscan", "enable_bitmapscan", "enable_sort"):
        await session.execute(text(f"SET LOCAL {setting} = off"))


async def test_vector_search_can_be_served_by_the_hnsw_index(
    engine: AsyncEngine, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second ORDER BY column after the distance rules out the index on PostgreSQL 16."""
    vectors = _clustered(60, 1)
    await _load(session, {PROJECT: list(vectors)})
    _use_index_from(monkeypatch, 0)
    await _no_other_ordered_path(session)
    backend = PgSearchBackend(session, PROJECT, MODEL_ID, DIM)
    (plan,) = await _plans(engine, session, backend, vectors[0].tolist())
    assert INDEX in plan
    # The query vector is parsed once, not once per row when the plan is generic.
    assert "InitPlan" in plan


async def test_large_projects_use_the_index_with_good_recall_and_full_filtered_results(
    engine: AsyncEngine, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = _clustered(3000, 2)
    ids = await _load(session, {PROJECT: list(mine), OTHER: list(_clustered(600, 3))})
    backend = PgSearchBackend(session, PROJECT, MODEL_ID, DIM)
    rng = np.random.default_rng(4)
    queries = _unit(mine[rng.integers(0, len(mine), 20)] + 0.03 * rng.standard_normal((20, DIM)))

    _use_index_from(monkeypatch, 1_000_000)
    exact = [[h.chunk_id for h in await backend.vector_search(q.tolist(), 40)] for q in queries]
    _use_index_from(monkeypatch, 500)
    await _no_other_ordered_path(session)
    (plan,) = await _plans(engine, session, backend, queries[0].tolist())
    assert INDEX in plan, plan
    recall = []
    with _statements(engine) as sent:
        for query, truth in zip(queries, exact, strict=True):
            hits = await backend.vector_search(query.tolist(), 40)
            assert len(hits) == 40
            assert set(ids[OTHER]).isdisjoint(h.chunk_id for h in hits)
            assert [h.score for h in hits] == sorted((h.score for h in hits), reverse=True)
            recall.append(len({h.chunk_id for h in hits} & set(truth)) / 40)
    assert len(sent) == len(queries)  # the index answered each one: no fall back to the exact scan
    assert float(np.mean(recall)) >= 0.95, recall

    even = RetrievalFilters(metadata={"even": True})
    hits = await backend.vector_search(queries[0].tolist(), 200, even)
    assert len(hits) == 200 and all(h.metadata == {"even": True} for h in hits)
    # The other project is a sixth of the index: its rows are still all found.
    small = PgSearchBackend(session, OTHER, MODEL_ID, DIM)
    _use_index_from(monkeypatch, 100)
    hits = await small.vector_search(queries[0].tolist(), 200)
    assert len(hits) == 200 and {h.chunk_id for h in hits} <= set(ids[OTHER])
    with_vectors = await small.vector_search(queries[0].tolist(), 5, with_vectors=True)
    assert all(h.vector is not None and len(h.vector) == DIM for h in with_vectors)


@pytest.mark.parametrize("copies", [8, 60])
@pytest.mark.parametrize("threshold", [0, 1_000_000], ids=["index", "exact"])
async def test_ties_at_the_cut_off_are_ordered_by_position(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch, copies: int, threshold: int
) -> None:
    """`copies` chunks share one vector and straddle k: the first k by position come back,
    whether the tie group ends inside the rows the inner query fetched (8) or not (60)."""
    base = _clustered(200, 5)
    query = base[0]
    vectors = list(base[1:]) + [query] * copies
    ids = await _load(session, {PROJECT: vectors})
    _use_index_from(monkeypatch, threshold)
    await _no_other_ordered_path(session)
    backend = PgSearchBackend(session, PROJECT, MODEL_ID, DIM)
    tied = ids[PROJECT][-copies:]
    for k in (1, 3, 5):
        hits = await backend.vector_search(query.tolist(), k)
        assert [h.chunk_id for h in hits] == tied[:k], k


async def test_similar_search_says_which_search_ran(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    vectors = _clustered(60, 6)
    ids = await _load(session, {PROJECT: list(vectors)})
    query = vectors[0].tolist()

    async def search() -> tuple[list[embedding_service.SimilarHit], str]:
        return await embedding_service.search_similar(
            session, PROJECT, model_id=MODEL_ID, dim=DIM, vector=query, limit=5
        )

    hits, index = await search()
    assert index == "exact" and hits[0].chunk_id == ids[PROJECT][0]
    _use_index_from(monkeypatch, 0)
    await _no_other_ordered_path(session)
    hits, index = await search()
    assert index == "hnsw" and hits[0].chunk_id == ids[PROJECT][0]
    # Where the planner prefers to sort, the reply does not claim the index.
    for setting in ("enable_seqscan", "enable_bitmapscan", "enable_sort"):
        await session.execute(text(f"SET LOCAL {setting} = on"))
    await session.execute(text("SET LOCAL enable_indexscan = off"))
    hits, index = await search()
    assert index == "exact" and len(hits) == 5
