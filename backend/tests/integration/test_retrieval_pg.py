"""Retrieval core on the Postgres backend: the shared contract plus Postgres-specific checks.

covers: F-RET-01, F-RET-02, F-RET-03, F-RET-04, F-RET-05, F-RET-09, F-RET-17
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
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


async def test_keyword_search_matches_any_term_on_the_postgres_backend(
    env: contract.ContractEnv,
) -> None:
    """A query mixing two documents' words finds both, as BM25 does (D18): a chunk does not need
    every word of the question."""
    result = await keyword(env.a, contract.request("pasta telescope", top_k=20))
    found = {env.corpus.filename(c.chunk_id) for c in result.chunks}
    assert {"cooking.txt", "astronomy.md"} <= found


async def test_keyword_search_ranks_a_chunk_with_more_of_the_terms_first(
    env: contract.ContractEnv,
) -> None:
    both = await keyword(env.a, contract.request("salted water boil xylophone"))
    assert both.chunks
    assert "salted water" in both.chunks[0].text


@pytest.mark.parametrize(
    "query",
    [
        '"salted water" -pasta or boil',
        "pasta & boil | !water <-> pot:* (water)",
        "it's the cook's 'pasta' d''oh",
        r"back\slash \' pasta \\ water",
        "'; DROP TABLE chunks; -- pasta",
        "http://example.com/a?x=1&y=2 cook@example.com pasta",
        "pasta " * 500,
    ],
)
async def test_keyword_search_reads_operators_and_punctuation_as_plain_text(
    env: contract.ContractEnv, query: str
) -> None:
    result = await keyword(env.a, contract.request(query))
    assert result.status == "ok" and result.chunks


@pytest.mark.parametrize("query", ["", "   ", "!!! ???", "the of and to", '""', "-", "' ' '", "\\"])
async def test_keyword_search_without_searchable_terms_is_empty(
    env: contract.ContractEnv, query: str
) -> None:
    assert await env.a.keyword_search(query, 5) == []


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


async def test_keyword_search_returns_the_indexed_text_of_a_contextual_chunk(
    env: contract.ContractEnv, session: AsyncSession
) -> None:
    """Rerankers score what was indexed (context included); the chunk text stays as it was."""
    chunk = env.corpus.of(contract.PROJECT_A)[0]
    indexed = f"Zeppelin handbook\n\n{chunk.text}"
    await session.execute(
        text("UPDATE chunks SET embed_text = :t WHERE id = :id"),
        {"t": indexed, "id": chunk.chunk_id},
    )
    (hit,) = await env.a.keyword_search("zeppelin", 5)
    assert hit.text == chunk.text and hit.ranking_text == indexed


# --- review B1 leftovers ------------------------------------------------------------------------


async def _set_text(session: AsyncSession, chunk_id: uuid.UUID, value: str) -> None:
    await session.execute(
        text("UPDATE chunks SET text = :t WHERE id = :id"), {"t": value, "id": chunk_id}
    )


@pytest.mark.parametrize(
    ("body", "query"),
    [
        ("Call client.connect(x) before sending.", "connect"),
        ("Call client.connect(x) before sending.", "client.connect"),
        ("Edit config.py to change it.", "config"),
        ("Call connect before sending.", "client.connect"),
        ("See docs/setup.md for more.", "setup"),
        ("Mail admin@example.com today.", "admin"),
    ],
)
async def test_keyword_search_splits_compound_tokens(
    env: contract.ContractEnv, session: AsyncSession, body: str, query: str
) -> None:
    """Postgres keeps `client.connect` as one host token (review B1-5)."""
    chunk = env.corpus.of(contract.PROJECT_A)[0]
    await _set_text(session, chunk.chunk_id, body)
    assert chunk.chunk_id in {h.chunk_id for h in await env.a.keyword_search(query, 5)}


async def test_compound_splitting_is_fast_on_a_long_word(
    env: contract.ContractEnv, session: AsyncSession
) -> None:
    chunk = env.corpus.of(contract.PROJECT_A)[0]
    await session.execute(text("SET LOCAL statement_timeout = '5s'"))
    await _set_text(session, chunk.chunk_id, "a" * 8000 + " " + "b." * 4000)


@pytest.mark.parametrize("first_ids", [(1, 2, 3), (3, 2, 1)])
async def test_equal_scores_are_ordered_by_position_not_chunk_id(
    env: contract.ContractEnv, session: AsyncSession, first_ids: tuple[int, int, int]
) -> None:
    """Re-chunking gives new random ids; the order of tied chunks must not change (review B1-6)."""
    source = env.corpus.of(contract.PROJECT_A)[0]
    for index, number in enumerate(first_ids):
        session.add(
            Chunk(
                id=uuid.UUID(int=number),
                document_id=source.document_id,
                project_id=contract.PROJECT_A,
                chunk_index=500 + index,
                text="quixotic zeppelin",
                start_char=0,
                end_char=17,
                chunking_method="fixed",
                chunk_size=512,
                chunk_overlap=50,
                config_hash="h",
                chunk_metadata={},
            )
        )
    await session.flush()
    in_order = [uuid.UUID(int=n) for n in first_ids]
    hits = await env.a.keyword_search("zeppelin", 2)
    assert [h.chunk_id for h in hits] == in_order[:2]
    result = await keyword(env.a, contract.request("zeppelin", top_k=3))
    assert [c.chunk_id for c in result.chunks] == in_order


def test_migration_0009_downgrades_and_upgrades(database_url: str) -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    config = Config(str(backend_dir / "alembic.ini"))
    config.set_main_option("script_location", str(backend_dir / "src/retrivex/db/migrations"))
    config.attributes["sqlalchemy_url"] = database_url

    async def expression() -> str:
        engine = create_async_engine(database_url)
        try:
            async with engine.connect() as conn:
                row = await conn.execute(
                    text(
                        "SELECT generation_expression FROM information_schema.columns "
                        "WHERE table_name = 'chunks' AND column_name = 'tsv'"
                    )
                )
                return str(row.scalar_one())
        finally:
            await engine.dispose()

    try:
        command.downgrade(config, "0008")
        assert "retrivex_compound_parts" not in asyncio.run(expression())
    finally:
        command.upgrade(config, "head")  # put the schema back for the tests that follow
    assert "retrivex_compound_parts" in asyncio.run(expression())
