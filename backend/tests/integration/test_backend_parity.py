"""The product's keyword search against the benchmark's, over the golden questions (D18).

covers: F-RET-02, F-RET-03, X-BEN-03
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from retrivex.bench import calibrate, parity
from retrivex.bench.golden import load_corpus, load_golden
from retrivex.providers.embeddings.base import get_embedder

ROOT = Path(__file__).resolve().parents[3]
MODEL = "retrivex-hash-384"
# The largest difference from the in-memory benchmark the product is allowed (the gap measured
# when this was written was about 0.03). With AND-ed terms the keyword gap was 0.52.
MAX_GAP = 0.1
# About one and a half of the 75 questions: the vector leg's index is approximate.
COMMITTED_TOLERANCE = 0.02


@pytest.fixture
async def session(database_url: str) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(database_url)
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        yield s
        await s.rollback()
    await engine.dispose()


@pytest.fixture
async def document(session: AsyncSession) -> dict[str, Any]:
    return await parity.run_parity(
        session,
        load_corpus(ROOT / "samples" / "corpus"),
        load_golden(ROOT / "samples" / "golden" / "acme.jsonl"),
        get_embedder(MODEL, calibrate.offline_settings()),
        corpus="corpus",
        golden="acme.jsonl",
    )


async def test_postgres_search_is_close_to_the_in_memory_benchmark(
    document: dict[str, Any],
) -> None:
    assert document["questions"] == 75
    assert document["questions_without_keyword_hit"] == {"memory": 0, "postgres": 0}
    for strategy in ("keyword", "hybrid"):
        memory, postgres = (document["results"][strategy][b] for b in parity.BACKENDS)
        for metric in ("mrr@10", "recall@10"):
            assert abs(memory[metric] - postgres[metric]) <= MAX_GAP, (strategy, metric)


async def test_committed_parity_figures_are_the_ones_measured_now(
    document: dict[str, Any],
) -> None:
    """The report prints `bench/results/parity/results.json`; `retrivex bench parity`
    regenerates it."""
    committed = json.loads((ROOT / "bench" / "results" / "parity" / "results.json").read_text())
    assert committed["questions"] == document["questions"]
    assert committed["chunks"] == document["chunks"]
    for strategy, backends in document["results"].items():
        for backend, metrics in backends.items():
            assert committed["results"][strategy][backend] == pytest.approx(
                metrics, abs=COMMITTED_TOLERANCE
            ), (strategy, backend)
