"""Retrieval core on the Postgres backend: the shared contract plus Postgres-specific checks.

covers: F-RET-01, F-RET-02, F-RET-03, F-RET-04, F-RET-05, F-RET-09, F-RET-17
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import retrieval_contract as contract
from retrivex.db.models.chunk import Chunk, ChunkEmbedding
from retrivex.db.models.document import Document
from retrivex.db.models.project import Project
from retrivex.db.models.user import User
from retrivex.retrieval.base import RetrievalFilters, RetrievalRequest
from retrivex.retrieval.pg_backend import PgSearchBackend
from retrivex.retrieval.strategies import hybrid, keyword

MODEL_ID = "retrivex-hash-384"


async def _load_corpus(session: AsyncSession, corpus: contract.Corpus) -> None:
    owner = User(email="retrieval@example.com", password_hash="x")
    session.add(owner)
    await session.flush()
    for project_id in (contract.PROJECT_A, contract.PROJECT_B):
        session.add(Project(id=project_id, owner_id=owner.id, name=f"p-{project_id.int}"))
    await session.flush()
    for info in corpus.docs.values():
        session.add(
            Document(
                id=info.document_id,
                owner_id=owner.id,
                project_id=info.project_id,
                filename=info.filename,
                original_filename=info.filename,
                file_path=f"k/{info.document_id}",
                file_type=info.file_type,
                extracted_text=info.text,
                status="ready",
            )
        )
    await session.flush()
    for c in corpus.chunks:
        session.add(
            Chunk(
                id=c.chunk_id,
                document_id=c.document_id,
                project_id=c.project_id,
                chunk_index=c.chunk_index,
                text=c.text,
                start_char=c.start_char,
                end_char=c.end_char,
                chunking_method="fixed",
                chunk_size=512,
                chunk_overlap=50,
                config_hash="h",
                chunk_metadata=c.metadata,
            )
        )
    await session.flush()
    for c in corpus.chunks:
        if c.vector is not None:
            session.add(
                ChunkEmbedding(
                    chunk_id=c.chunk_id,
                    model_id=MODEL_ID,
                    dim=contract.DIM,
                    provider="hash",
                    embedding=list(c.vector),
                )
            )
    await session.commit()


@pytest.fixture
async def session(database_url: str) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(database_url)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


@pytest.fixture
async def env(session: AsyncSession) -> contract.ContractEnv:
    corpus = contract.build_corpus()
    await _load_corpus(session, corpus)
    return contract.ContractEnv(
        corpus,
        lambda project_id: PgSearchBackend(session, project_id, MODEL_ID, contract.DIM),
    )


@pytest.mark.parametrize("case", contract.CASES, ids=lambda c: c.__name__)
async def test_contract(
    case: Callable[[contract.ContractEnv], Awaitable[None]], env: contract.ContractEnv
) -> None:
    await case(env)


async def test_vector_search_uses_the_partial_hnsw_index(
    env: contract.ContractEnv, session: AsyncSession
) -> None:
    """The query's predicate and expression match the per-dimension index (D16)."""
    literal = "[" + ",".join(["0.1"] * contract.DIM) + "]"
    # Once the test table has statistics the planner prefers a btree scan plus a sort on 50 rows;
    # turn those off so that the only ordered access path left is the HNSW index.
    for setting in ("enable_seqscan", "enable_bitmapscan", "enable_sort"):
        await session.execute(text(f"SET LOCAL {setting} = off"))
    plan = (
        await session.execute(
            text(
                "EXPLAIN SELECT e.chunk_id FROM chunk_embeddings e "
                "WHERE e.model_id = :m AND e.dim = 384 "
                "ORDER BY e.embedding::vector(384) <=> CAST(CAST(:q AS text) AS vector(384)) "
                "LIMIT 5"
            ),
            {"m": MODEL_ID, "q": literal},
        )
    ).all()
    assert "hnsw" in "\n".join(row[0] for row in plan).lower()


async def test_keyword_search_is_and_semantics_on_the_postgres_backend(
    env: contract.ContractEnv,
) -> None:
    """websearch_to_tsquery ANDs the words: a query mixing two documents' words matches nothing,
    which the memory backend (BM25 any-term) does not do; documented in D18."""
    result = await keyword(env.a, contract.request("pasta telescope"))
    assert result.chunks == []


async def test_filters_with_hybrid_return_top_k_from_the_filtered_set(
    env: contract.ContractEnv,
) -> None:
    filters = RetrievalFilters(metadata={"topic": "astronomy"})
    result = await hybrid(
        env.a,
        RetrievalRequest(
            query="stars and galaxies",
            query_vector=contract.hash_embed("stars and galaxies", contract.DIM),
            top_k=5,
            filters=filters,
        ),
    )
    assert len(result.chunks) == 5
    assert all(c.metadata["topic"] == "astronomy" for c in result.chunks)
