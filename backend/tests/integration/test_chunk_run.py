"""Chunk persistence, the embedding job, per-dimension vectors, browsing and similarity search.

covers: F-CHK-02, F-CHK-14, F-CHK-15, F-EMB-05, F-EMB-08, F-CHK-11
"""

import asyncio
import dataclasses
import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import insert, select, text

from retrivex import compute
from retrivex.chunking import ChunkConfig, chunk_text
from retrivex.config import Settings
from retrivex.db.models.chunk import Chunk
from retrivex.db.models.document import Document
from retrivex.ingest.processing import JOB_KIND as PROCESS_KIND
from retrivex.ingest.processing import process_document
from retrivex.jobs import queue
from retrivex.jobs.worker import JobCancelledError, JobContext, Worker
from retrivex.main import create_app
from retrivex.providers.embeddings.hash import HashEmbedder, hash_embed
from retrivex.providers.errors import ProviderError
from retrivex.providers.llm.base import LLMResult, Usage
from retrivex.services import chunking_service, embedding_service

P = "/api/v1/projects"
D = "/api/v1/documents"
C = "/api/v1/chunks"

TOPICS = {
    "astronomy.txt": (
        "Astronomy notes. A telescope gathers light from distant galaxies and nebulae. "
        "Astronomers measure the redshift of galaxies to estimate how fast the universe expands. "
        "Orbits of planets follow elliptical paths around the star. " * 6
    ),
    "cooking.txt": (
        "Cooking notes. Knead the bread dough until it is smooth, then let the yeast rise. "
        "A hot oven gives the loaf a crisp crust and a soft crumb. "
        "Season the soup with salt and fresh herbs before serving. " * 6
    ),
    "gardening.txt": (
        "Gardening notes. Tomato seedlings need sunlight and regular watering in spring. "
        "Compost improves the soil and helps roses and beans grow strong roots. "
        "Prune the apple tree in winter to encourage new branches. " * 6
    ),
}
CONFIG = {"method": "recursive", "chunk_size": 200, "overlap": 20}


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return Settings(
        database_url=database_url,
        environment="test",
        upload_dir=str(tmp_path / "uploads"),
        job_backoff_base_seconds=0,
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def worker(app: FastAPI, settings: Settings) -> Worker:
    return Worker(
        app.state.sessionmaker,
        settings,
        handlers={
            PROCESS_KIND: process_document,
            chunking_service.JOB_KIND: chunking_service.run_project_chunking,
        },
    )


@pytest.fixture
async def corpus(
    client: httpx.AsyncClient,
    signup,
    worker: Worker,  # type: ignore[no-untyped-def]
) -> AsyncIterator[tuple[str, dict[str, str], dict[str, str]]]:
    """A project with 3 processed text documents: (project id, headers, filename -> document id)."""
    headers = await signup()
    pid = (await client.post(P, json={"name": "chunks"}, headers=headers)).json()["id"]
    ids: dict[str, str] = {}
    for name, body in TOPICS.items():
        resp = await client.post(
            f"{P}/{pid}/documents", files={"file": (name, body.encode())}, headers=headers
        )
        assert resp.status_code == 201, resp.text
        ids[name] = resp.json()["id"]
    assert await worker.run_until_idle() == 3
    yield pid, headers, ids


async def run_chunking(
    client: httpx.AsyncClient,
    worker: Worker,
    pid: str,
    headers: dict[str, str],
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """POST /chunk, run the worker, return the finished job's result."""
    resp = await client.post(f"{P}/{pid}/chunk", json=body or {"config": CONFIG}, headers=headers)
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["job_id"]
    await worker.run_until_idle()
    job = (await client.get(f"/api/v1/jobs/{job_id}", headers=headers)).json()
    assert job["status"] == "completed", job
    return dict(job["result"])


async def status(
    client: httpx.AsyncClient, pid: str, h: dict[str, str], **q: str
) -> dict[str, Any]:
    resp = await client.get(f"{P}/{pid}/chunk-status", params=q, headers=h)
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


# -- the run ----------------------------------------------------------------------------------


async def test_chunking_three_documents_embeds_everything(
    client: httpx.AsyncClient, corpus, worker: Worker
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-CHK-02, F-EMB-05
    pid, h, ids = corpus
    before = await status(client, pid, h)
    assert before["total_chunks"] == 0 and before["is_complete"] is False

    result = await run_chunking(client, worker, pid, h)
    assert [f["status"] for f in result["files"]] == ["done", "done", "done"]
    assert [f["filename"] for f in result["files"]] == sorted(TOPICS)
    assert result["status"] == "completed"
    assert result["provider"] == "retrivex" and result["embedding_model"] == "retrivex-hash-384"
    total = result["total_chunks"]
    assert total == sum(f["chunks"] for f in result["files"]) > 3

    st = await status(client, pid, h)
    assert st == {
        "project_id": pid,
        "embedding_model": "retrivex-hash-384",
        "total_chunks": total,
        "embedded_chunks": total,
        "is_complete": True,
    }
    project = (await client.get(f"{P}/{pid}", headers=h)).json()
    assert project["total_chunks"] == total
    assert project["corpus_config"]["embedding_model"] == "retrivex-hash-384"
    assert project["corpus_config"]["chunking"]["chunk_size"] == 200
    doc = (await client.get(f"{D}/{ids['cooking.txt']}", headers=h)).json()
    assert (
        doc["chunk_count"]
        == next(f for f in result["files"] if f["filename"] == "cooking.txt")["chunks"]
    )


async def test_rerun_without_force_skips_and_force_rechunks(
    client: httpx.AsyncClient, corpus, worker: Worker
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-CHK-02
    pid, h, _ = corpus
    first = await run_chunking(client, worker, pid, h)
    page = (await client.get(f"{P}/{pid}/chunks", headers=h)).json()
    first_ids = {c["id"] for c in page["items"]}

    again = await run_chunking(client, worker, pid, h)
    assert [f["status"] for f in again["files"]] == ["skipped"] * 3
    assert again["total_chunks"] == first["total_chunks"] and again["is_complete"] is True
    page2 = (await client.get(f"{P}/{pid}/chunks", headers=h)).json()
    assert {c["id"] for c in page2["items"]} == first_ids  # untouched

    changed = await run_chunking(
        client, worker, pid, h, {"config": {**CONFIG, "chunk_size": 300, "overlap": 30}}
    )
    assert [f["status"] for f in changed["files"]] == ["done"] * 3
    assert changed["total_chunks"] < first["total_chunks"]
    assert (await status(client, pid, h))["is_complete"] is True

    forced = await run_chunking(client, worker, pid, h, {"force": True})  # stored config reused
    assert [f["status"] for f in forced["files"]] == ["done"] * 3
    assert forced["config"]["chunk_size"] == 300


async def test_a_768_dimension_model_is_stored_next_to_the_384_one(
    client: httpx.AsyncClient, corpus, worker: Worker, app: FastAPI
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-EMB-08
    pid, h, _ = corpus
    r384 = await run_chunking(client, worker, pid, h)
    r768 = await run_chunking(
        client, worker, pid, h, {"config": CONFIG, "embedding_model": "retrivex-hash-768"}
    )
    assert [f["status"] for f in r768["files"]] == ["skipped"] * 3  # chunks reused, vectors added
    assert r768["embedding"]["dim"] == 768
    assert r768["embedding"]["embedded_now"] == r384["total_chunks"]
    assert (await status(client, pid, h, embedding_model="retrivex-hash-768"))["is_complete"]
    assert (await status(client, pid, h, embedding_model="retrivex-hash-384"))["is_complete"]

    chunk_id = (await client.get(f"{P}/{pid}/chunks", headers=h)).json()["items"][0]["id"]
    detail = (await client.get(f"{C}/{chunk_id}", headers=h)).json()
    assert detail["embeddings"] == [
        {"model_id": "retrivex-hash-384", "dim": 384, "provider": "retrivex"},
        {"model_id": "retrivex-hash-768", "dim": 768, "provider": "retrivex"},
    ]
    assert "embedding" not in detail and "vector" not in detail

    async with app.state.sessionmaker() as session:
        dims = (
            await session.execute(
                text("SELECT dim, vector_dims(embedding) FROM chunk_embeddings GROUP BY 1, 2")
            )
        ).all()
        indexes = {
            row[0]
            for row in await session.execute(
                text("SELECT indexname FROM pg_indexes WHERE tablename = 'chunk_embeddings'")
            )
        }
    assert sorted(dims) == [(384, 384), (768, 768)]
    async with app.state.sessionmaker() as session:
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        for dim in (384, 768):
            plan = "\n".join(
                row[0]
                for row in await session.execute(
                    text(
                        f"EXPLAIN SELECT chunk_id FROM chunk_embeddings WHERE dim = {dim} "
                        f"ORDER BY embedding::vector({dim}) <=> "
                        f"CAST(CAST('[' || repeat('0.1,', {dim - 1}) || '0.1]' AS text) "
                        f"AS vector({dim})) LIMIT 5"
                    )
                )
            )
            assert f"ix_chunk_embeddings_hnsw_{dim}" in plan, plan
    assert {f"ix_chunk_embeddings_hnsw_{n}" for n in (384, 768, 1024, 1536)} <= indexes


# -- similarity search ----------------------------------------------------------------------


async def test_similarity_search_returns_the_expected_top_chunk(
    client: httpx.AsyncClient, corpus, worker: Worker
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-CHK-15
    pid, h, ids = corpus
    await run_chunking(client, worker, pid, h)
    by_text = await client.post(
        f"{P}/{pid}/chunks/similar",
        json={
            "text": "How fast do galaxies expand in the universe? redshift telescope",
            "limit": 3,
        },
        headers=h,
    )
    assert by_text.status_code == 200, by_text.text
    body = by_text.json()
    assert body["provider"] == "retrivex" and body["dim"] == 384
    assert body["index"] == "exact"  # a small project is scanned exactly (test_vector_index)
    assert len(body["items"]) == 3
    assert body["items"][0]["document_id"] == ids["astronomy.txt"]
    scores = [i["score"] for i in body["items"]]
    assert scores == sorted(scores, reverse=True)
    wide = (
        await client.post(
            f"{P}/{pid}/chunks/similar",
            json={"text": "galaxies redshift telescope universe", "limit": 100},
            headers=h,
        )
    ).json()["items"]
    other = [i["score"] for i in wide if i["document_id"] != ids["astronomy.txt"]]
    assert other and wide[0]["score"] > max(other)  # the on-topic document wins strictly

    vector = hash_embed("bread dough yeast oven crust", 384)
    by_vector = await client.post(
        f"{P}/{pid}/chunks/similar", json={"vector": vector, "limit": 1}, headers=h
    )
    assert by_vector.status_code == 200
    top = by_vector.json()
    assert top["provider"] is None
    assert top["items"][0]["document_id"] == ids["cooking.txt"]

    only_doc = await client.post(
        f"{P}/{pid}/chunks/similar",
        json={"vector": vector, "limit": 50, "document_id": ids["gardening.txt"]},
        headers=h,
    )
    assert {i["document_id"] for i in only_doc.json()["items"]} == {ids["gardening.txt"]}


async def test_wrong_or_invalid_vectors_are_422(
    client: httpx.AsyncClient, corpus, worker: Worker
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-CHK-15
    pid, h, _ = corpus
    await run_chunking(client, worker, pid, h)
    url = f"{P}/{pid}/chunks/similar"
    short = await client.post(url, json={"vector": [0.1] * 383}, headers=h)
    assert short.status_code == 422
    assert short.json()["error"]["details"] == {
        "expected": 384,
        "received": 383,
        "model": "retrivex-hash-384",
    }
    wrong_model = await client.post(
        url, json={"vector": [0.1] * 384, "embedding_model": "retrivex-hash-768"}, headers=h
    )
    assert wrong_model.status_code == 422
    nan = await client.post(
        url,
        content='{"vector": [NaN' + ", 0.5" * 383 + "]}",
        headers={**h, "Content-Type": "application/json"},
    )
    assert nan.status_code == 422
    for body in (
        {},
        {"text": "a", "vector": [0.1] * 384},
        {"vector": []},
        {"text": "x", "limit": 0},
    ):
        resp = await client.post(url, json=body, headers=h)
        assert resp.status_code == 422, body
    unknown = await client.post(url, json={"text": "x", "embedding_model": "nope"}, headers=h)
    assert unknown.status_code == 400


# -- browsing -------------------------------------------------------------------------------


async def test_chunk_browsing_pagination_order_and_not_found(
    client: httpx.AsyncClient, corpus, worker: Worker
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-CHK-14
    pid, h, ids = corpus
    await run_chunking(client, worker, pid, h)
    doc_chunks = (await client.get(f"{D}/{ids['gardening.txt']}/chunks", headers=h)).json()
    assert [c["chunk_index"] for c in doc_chunks["items"]] == list(range(doc_chunks["total"]))
    assert all(c["filename"] == "gardening.txt" for c in doc_chunks["items"])
    assert doc_chunks["page"] == 1 and doc_chunks["per_page"] == 50

    page = (await client.get(f"{P}/{pid}/chunks", params={"per_page": 5}, headers=h)).json()
    assert len(page["items"]) == 5 and page["per_page"] == 5
    everything = (await client.get(f"{P}/{pid}/chunks", params={"per_page": 200}, headers=h)).json()
    order = [(c["filename"], c["chunk_index"]) for c in everything["items"]]
    assert order == sorted(order) and everything["total"] == len(order)
    first = everything["items"][0]
    assert first["text"] and first["chunking_method"] == "recursive" and first["token_count"] > 0
    assert first["metadata"] is not None and first["start_char"] < first["end_char"]

    assert (
        await client.get(f"{P}/{pid}/chunks", params={"per_page": 201}, headers=h)
    ).status_code == 422
    assert (
        await client.get(f"{D}/{ids['gardening.txt']}/chunks", params={"per_page": 101}, headers=h)
    ).status_code == 422
    assert (await client.get(f"{C}/{uuid.uuid4()}", headers=h)).status_code == 404
    assert (await client.get(f"{D}/{uuid.uuid4()}/chunks", headers=h)).status_code == 404


async def test_other_users_cannot_see_or_run_chunks(
    client: httpx.AsyncClient, corpus, worker: Worker, signup
) -> None:  # type: ignore[no-untyped-def]
    pid, h, ids = corpus
    await run_chunking(client, worker, pid, h)
    chunk_id = (await client.get(f"{P}/{pid}/chunks", headers=h)).json()["items"][0]["id"]
    other = await signup("other@example.com")
    assert (await client.get(f"{C}/{chunk_id}", headers=other)).status_code == 404
    assert (await client.get(f"{P}/{pid}/chunks", headers=other)).status_code == 404
    assert (await client.get(f"{P}/{pid}/chunk-status", headers=other)).status_code == 404
    assert (await client.get(f"{D}/{ids['cooking.txt']}/chunks", headers=other)).status_code == 404
    assert (await client.post(f"{P}/{pid}/chunk", json={}, headers=other)).status_code == 404
    assert (
        await client.post(f"{P}/{pid}/chunks/similar", json={"text": "x"}, headers=other)
    ).status_code == 404
    assert (await client.get(f"{P}/{pid}/chunks")).status_code == 401


# -- validation of the run -------------------------------------------------------------------


async def test_run_validation(client: httpx.AsyncClient, signup, corpus) -> None:  # type: ignore[no-untyped-def]
    # covers: F-CHK-02
    pid, h, _ = corpus
    empty = (await client.post(P, json={"name": "empty"}, headers=h)).json()["id"]
    assert (await client.post(f"{P}/{empty}/chunk", json={}, headers=h)).status_code == 400
    bad_method = await client.post(
        f"{P}/{pid}/chunk", json={"config": {"method": "nope"}}, headers=h
    )
    assert bad_method.status_code == 400 and "Unknown chunking method" in bad_method.text
    bad_model = await client.post(f"{P}/{pid}/chunk", json={"embedding_model": "nope"}, headers=h)
    assert bad_model.status_code == 400
    no_key = await client.post(
        f"{P}/{pid}/chunk", json={"embedding_model": "text-embedding-3-small"}, headers=h
    )
    assert no_key.status_code == 503  # typed "missing_api_key", never a silent fallback
    overlap = await client.post(
        f"{P}/{pid}/chunk", json={"config": {"chunk_size": 100, "overlap": 100}}, headers=h
    )
    assert overlap.status_code == 422
    extra = await client.post(f"{P}/{pid}/chunk", json={"chunk_size": 100}, headers=h)
    assert extra.status_code == 422


async def test_a_stored_config_that_breaks_a_rule_is_reported_not_a_500(
    client: httpx.AsyncClient, app: FastAPI, corpus
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-CHK-02. A run saved before the overlap rule left its config on the project.
    pid, h, _ = corpus
    stored = {"chunking": {"method": "recursive", "chunk_size": 512, "overlap": 511}}
    async with app.state.sessionmaker() as session:
        await session.execute(
            text("UPDATE projects SET corpus_config = CAST(:c AS jsonb) WHERE id = :id"),
            {"c": json.dumps(stored), "id": pid},
        )
        await session.commit()
    run = await client.post(f"{P}/{pid}/chunk", json={}, headers=h)
    assert run.status_code == 422, run.text
    error = run.json()["error"]
    assert error["code"] == "VALIDATION_ERROR"
    assert "at most half of chunk_size" in error["message"]
    project = await client.get(f"{P}/{pid}", headers=h)
    assert project.status_code == 200 and project.json()["corpus_config"] == stored
    replaced = await client.post(f"{P}/{pid}/chunk", json={"config": CONFIG}, headers=h)
    assert replaced.status_code == 202, replaced.text


async def test_a_second_run_while_one_is_queued_is_a_409(
    client: httpx.AsyncClient, corpus, worker: Worker
) -> None:  # type: ignore[no-untyped-def]
    pid, h, _ = corpus
    first = await client.post(f"{P}/{pid}/chunk", json={}, headers=h)
    assert first.status_code == 202
    second = await client.post(f"{P}/{pid}/chunk", json={}, headers=h)
    assert second.status_code == 409
    await worker.run_until_idle()
    assert (await client.post(f"{P}/{pid}/chunk", json={}, headers=h)).status_code == 202


async def test_documents_that_are_not_ready_report_extraction_failed(
    client: httpx.AsyncClient, signup, worker: Worker
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-CHK-02
    h = await signup()
    pid = (await client.post(P, json={"name": "mixed"}, headers=h)).json()["id"]
    good = TOPICS["cooking.txt"].encode()
    await client.post(f"{P}/{pid}/documents", files={"file": ("good.txt", good)}, headers=h)
    await client.post(
        f"{P}/{pid}/documents", files={"file": ("bad.pdf", b"%PDF-1.4 junk")}, headers=h
    )
    await worker.run_until_idle()
    result = await run_chunking(client, worker, pid, h)
    by_name = {f["filename"]: f for f in result["files"]}
    assert by_name["good.txt"]["status"] == "done"
    assert by_name["bad.pdf"]["status"] == "extraction_failed" and by_name["bad.pdf"]["error"]
    assert result["is_complete"] is True


# -- invalidation and cascade -----------------------------------------------------------------


async def test_reprocessing_invalidates_chunks_and_deleting_cascades(
    client: httpx.AsyncClient, corpus, worker: Worker, app: FastAPI
) -> None:  # type: ignore[no-untyped-def]
    pid, h, ids = corpus
    result = await run_chunking(client, worker, pid, h)
    cooking = next(f for f in result["files"] if f["filename"] == "cooking.txt")["chunks"]
    other = result["total_chunks"] - cooking

    resp = await client.post(f"{D}/{ids['cooking.txt']}/reprocess", headers=h)
    assert resp.status_code == 202
    assert (await client.get(f"{D}/{ids['cooking.txt']}/chunks", headers=h)).json()["total"] == 0
    project = (await client.get(f"{P}/{pid}", headers=h)).json()
    assert project["total_chunks"] == other
    await worker.run_until_idle()  # extraction runs again; chunks stay gone until the next run
    st = await status(client, pid, h)
    assert st["total_chunks"] == other and st["is_complete"] is True

    rerun = await run_chunking(client, worker, pid, h)
    statuses = {f["filename"]: f["status"] for f in rerun["files"]}
    assert statuses == {
        "astronomy.txt": "skipped",
        "cooking.txt": "done",
        "gardening.txt": "skipped",
    }
    assert rerun["total_chunks"] == result["total_chunks"]

    assert (await client.delete(f"{D}/{ids['astronomy.txt']}", headers=h)).status_code == 200
    async with app.state.sessionmaker() as session:
        remaining = (await session.execute(text("SELECT count(*) FROM chunks"))).scalar_one()
        orphans = (
            await session.execute(
                text(
                    "SELECT count(*) FROM chunk_embeddings e WHERE NOT EXISTS "
                    "(SELECT 1 FROM chunks c WHERE c.id = e.chunk_id)"
                )
            )
        ).scalar_one()
    assert orphans == 0
    assert (await client.get(f"{P}/{pid}", headers=h)).json()["total_chunks"] == remaining


# -- contextual chunks and the generated tsvector ---------------------------------------------


async def test_contextual_chunks_persist_embed_text_stats_and_keyword_index(
    client: httpx.AsyncClient, corpus, worker: Worker, app: FastAPI
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-CHK-11
    pid, h, ids = corpus
    result = await run_chunking(
        client, worker, pid, h, {"config": {**CONFIG, "method": "contextual"}}
    )
    stats = result["contextual"]
    assert stats["failures"] == 0 and stats["provider"] == "fake"
    assert result["context_provider"] == "fake" and result["is_complete"] is True

    chunk_id = (await client.get(f"{D}/{ids['cooking.txt']}/chunks", headers=h)).json()["items"][0][
        "id"
    ]
    detail = (await client.get(f"{C}/{chunk_id}", headers=h)).json()
    assert detail["embed_text"] == detail["metadata"]["context"] + "\n\n" + detail["text"]
    assert "embed_text" not in detail["metadata"]  # lives in its own column
    assert detail["metadata"]["context_source"] == "deterministic"  # fake LLM is labelled as such
    assert detail["metadata"]["context_provider"] == "fake"
    assert "cooking.txt" in detail["metadata"]["context"]

    # The keyword index sees the context: the file name is in no chunk text but is searchable.
    async with app.state.sessionmaker() as session:
        hits = (
            await session.execute(
                text(
                    "SELECT count(*) FROM chunks WHERE tsv @@ plainto_tsquery('english', 'cooking')"
                )
            )
        ).scalar_one()
        plain = (
            await session.execute(
                text(
                    "SELECT count(*) FROM chunks WHERE to_tsvector('english', text) "
                    "@@ plainto_tsquery('english', 'gardening.txt')"
                )
            )
        ).scalar_one()
    assert hits > 0 and plain == 0


# -- the embedding step ----------------------------------------------------------------------


class _CountingEmbedder:
    """A hash embedder that counts calls and can fail chosen calls (never touches the network)."""

    def __init__(self, fail_calls: frozenset[int] = frozenset(), batch_size: int = 512) -> None:
        self._inner = HashEmbedder("retrivex-hash-384", 384)
        self.model_id, self.provider, self.dim = "retrivex-hash-384", "retrivex", 384
        self.max_tokens, self.batch_size, self.price_per_million_tokens = 8192, batch_size, 0.0
        self.calls: list[int] = []
        self._fail = fail_calls

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(len(texts))
        if len(self.calls) in self._fail:
            raise ProviderError("boom", provider="test", reason="upstream_error")
        return await self._inner.embed_documents(texts)

    async def embed_query(self, text: str) -> list[float]:
        return await self._inner.embed_query(text)


async def _seed_chunks(app: FastAPI, headers: dict[str, str], pid: str, count: int) -> None:
    async with app.state.sessionmaker() as session:
        document = (
            (await session.execute(select(Document).where(Document.project_id == uuid.UUID(pid))))
            .scalars()
            .first()
        )
        assert document is not None
        rows = [
            {
                "id": uuid.uuid4(),
                "document_id": document.id,
                "project_id": document.project_id,
                "chunk_index": i,
                "text": f"chunk number {i} about topic {i % 7}",
                "start_char": 0,
                "end_char": 10,
                "chunking_method": "fixed",
                "chunk_size": 512,
                "chunk_overlap": 50,
                "config_hash": "x",
                "chunk_metadata": {},
                "token_count": 6,
            }
            for i in range(count)
        ]
        await session.execute(insert(Chunk), rows)
        await session.commit()


async def test_250_chunks_are_embedded_in_three_batches_of_at_most_100(
    client: httpx.AsyncClient, corpus, app: FastAPI
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-EMB-05
    pid, h, _ = corpus
    await _seed_chunks(app, h, pid, 250)
    embedder = _CountingEmbedder()
    report = await embedding_service.embed_missing(
        app.state.sessionmaker,
        uuid.UUID(pid),
        embedder,  # type: ignore[arg-type]
    )
    assert embedder.calls == [100, 100, 50]
    assert report.embedded == 250 and report.failed == 0 and report.failures == []
    assert (await status(client, pid, h))["embedded_chunks"] == 250
    again = await embedding_service.embed_missing(
        app.state.sessionmaker,
        uuid.UUID(pid),
        embedder,  # type: ignore[arg-type]
    )
    assert again.embedded == 0 and embedder.calls == [100, 100, 50]  # nothing left to embed


async def test_a_failed_batch_is_retried_then_reported_and_the_rest_succeed(
    client: httpx.AsyncClient, corpus, app: FastAPI
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-EMB-05
    pid, h, _ = corpus
    await _seed_chunks(app, h, pid, 250)
    # Calls 1 = batch 0 ok; 2 and 3 = batch 1 and its retry (both fail); 4 = batch 2 ok.
    embedder = _CountingEmbedder(fail_calls=frozenset({2, 3}))
    report = await embedding_service.embed_missing(
        app.state.sessionmaker,
        uuid.UUID(pid),
        embedder,  # type: ignore[arg-type]
    )
    assert embedder.calls == [100, 100, 100, 50]
    assert report.embedded == 150 and report.failed == 100 and len(report.failures) == 1
    failure = report.as_dict()["failures"][0]
    assert failure["batch_index"] == 1 and failure["chunks"] == 100 and failure["error"]
    st = await status(client, pid, h)
    assert st["embedded_chunks"] == 150 and st["total_chunks"] == 250 and st["is_complete"] is False
    # A later run embeds exactly the chunks that failed.
    healthy = _CountingEmbedder()
    retry = await embedding_service.embed_missing(
        app.state.sessionmaker,
        uuid.UUID(pid),
        healthy,  # type: ignore[arg-type]
    )
    assert retry.embedded == 100 and (await status(client, pid, h))["is_complete"] is True


async def test_a_vector_of_the_wrong_size_is_rejected_before_anything_is_written(
    corpus, app: FastAPI
) -> None:  # type: ignore[no-untyped-def]
    # covers: F-EMB-08
    pid, h, _ = corpus
    await _seed_chunks(app, h, pid, 2)
    embedder = _CountingEmbedder()
    async with app.state.sessionmaker() as session:
        ids = list((await session.execute(select(Chunk.id))).scalars())[:2]
        with pytest.raises(embedding_service.VectorError):
            await embedding_service.store_embeddings(session, embedder, ids, [[0.1] * 1536] * 2)  # type: ignore[arg-type]
        await session.rollback()
        count = (await session.execute(text("SELECT count(*) FROM chunk_embeddings"))).scalar_one()
    assert count == 0


def test_job_result_is_json_serialisable() -> None:
    report = embedding_service.EmbedReport("m", "p", 4)
    assert json.dumps(report.as_dict())


# -- review A2: failed contexts, overlapping writers, filtered search, preview ---------------------


class _FlakyLLM:
    """A model that is not the offline fake; fails the calls numbered in `fail`."""

    provider = "test"
    default_model = "m"

    def __init__(self, fail: frozenset[int] = frozenset({1})) -> None:
        self.calls = 0
        self._fail = fail

    async def complete(self, messages: Any, **kwargs: Any) -> LLMResult:
        self.calls += 1
        if self.calls in self._fail:
            raise ProviderError("boom", provider="test", reason="upstream_error")
        return LLMResult(
            text="Written by the model.",
            provider="test",
            model="m",
            usage=Usage(prompt_tokens=1, completion_tokens=1),
            latency_ms=1.0,
            cost_usd=0.0,
        )


async def _context_sources(client: httpx.AsyncClient, pid: str, h: dict[str, str]) -> list[str]:
    page = (await client.get(f"{P}/{pid}/chunks", params={"per_page": 200}, headers=h)).json()
    return [c["metadata"]["context_source"] for c in page["items"]]


async def test_a_failed_context_makes_the_run_partial_and_is_retried(
    client: httpx.AsyncClient, corpus, worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    # Review A2-2. covers: F-CHK-11
    pid, h, _ = corpus
    llm = _FlakyLLM()
    monkeypatch.setattr(chunking_service, "get_llm", lambda settings: llm)
    body = {"config": {**CONFIG, "method": "contextual"}}

    first = await run_chunking(client, worker, pid, h, body)
    assert first["status"] == "partial" and first["contextual"]["failures"] == 1
    assert [f.get("context_failures") for f in first["files"]] == [1, None, None]
    assert (await _context_sources(client, pid, h)).count("deterministic") == 1

    again = await run_chunking(client, worker, pid, h, body)
    assert [f["status"] for f in again["files"]] == ["done", "skipped", "skipped"]
    assert again["status"] == "completed"
    assert set(await _context_sources(client, pid, h)) == {"llm"}

    third = await run_chunking(client, worker, pid, h, body)
    assert [f["status"] for f in third["files"]] == ["skipped"] * 3


async def test_two_queue_requests_at_once_queue_one_job(
    client: httpx.AsyncClient, corpus, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    # Review A2-3: both requests passed the "is a job active" check.
    pid, h, _ = corpus
    enqueue = queue.enqueue

    async def slow_enqueue(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(0.3)  # keep the window between the check and the insert open
        return await enqueue(*args, **kwargs)

    monkeypatch.setattr(queue, "enqueue", slow_enqueue)
    both = await asyncio.gather(
        *(client.post(f"{P}/{pid}/chunk", json={}, headers=h) for _ in range(2))
    )
    assert sorted(r.status_code for r in both) == [202, 409]


async def _duplicated_chunks(app: FastAPI) -> int:
    async with app.state.sessionmaker() as session:
        return int(
            (
                await session.execute(
                    text(
                        "SELECT count(*) FROM (SELECT 1 FROM chunks "
                        "GROUP BY document_id, chunk_index HAVING count(*) > 1) d"
                    )
                )
            ).scalar_one()
        )


async def test_two_runs_at_once_leave_one_set_of_chunks(
    client: httpx.AsyncClient,
    corpus,
    worker: Worker,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # type: ignore[no-untyped-def]
    # Review A2-3: whatever let two runs overlap, the writes themselves must not add up.
    pid, h, _ = corpus
    owner = uuid.UUID((await client.get("/api/v1/auth/me", headers=h)).json()["id"])
    payload = {
        "project_id": pid,
        "config": CONFIG,
        "embedding_model": "retrivex-hash-384",
        "force": True,
    }
    async with app.state.sessionmaker() as session:
        for _ in range(2):
            await queue.enqueue(
                session, owner_id=owner, kind=chunking_service.JOB_KIND, payload=payload
            )
    delete_chunks = chunking_service.delete_document_chunks

    async def slow_delete(*args: Any) -> int:
        removed = await delete_chunks(*args)
        await asyncio.sleep(0.2)  # the other run gets here before this one has committed
        return removed

    monkeypatch.setattr(chunking_service, "delete_document_chunks", slow_delete)
    await asyncio.gather(worker.run_one(), worker.run_one())
    await worker.run_until_idle()
    assert await _duplicated_chunks(app) == 0
    total = (await status(client, pid, h))["total_chunks"]
    assert total == sum(len(chunk_text(b, ChunkConfig(**CONFIG))) for b in TOPICS.values())


async def _claimed_context(app: FastAPI, settings: Settings, owner: uuid.UUID) -> JobContext:
    async with app.state.sessionmaker() as session:
        await queue.enqueue(session, owner_id=owner, kind=chunking_service.JOB_KIND, payload={})
    async with app.state.sessionmaker() as session:
        job = await queue.claim(session, "lease-1")
    assert job is not None
    return JobContext(
        job_id=job.id,
        owner_id=owner,
        kind=job.kind,
        payload={},
        attempt=1,
        lease="lease-1",
        sessionmaker=app.state.sessionmaker,
        settings=settings,
    )


async def test_a_run_that_lost_its_job_or_its_text_writes_nothing(
    client: httpx.AsyncClient, corpus, worker: Worker, app: FastAPI, settings: Settings
) -> None:  # type: ignore[no-untyped-def]
    # Review A2-3: a cancelled handler, and a run that overlapped a reprocess.
    pid, h, ids = corpus
    await run_chunking(client, worker, pid, h)
    before = (await status(client, pid, h))["total_chunks"]
    owner = uuid.UUID((await client.get("/api/v1/auth/me", headers=h)).json()["id"])
    ctx = await _claimed_context(app, settings, owner)
    async with app.state.sessionmaker() as session:
        document = await session.get(Document, uuid.UUID(ids["cooking.txt"]))
        assert document is not None
        session.expunge(document)

    stale = dataclasses.replace(ctx, lease="another")
    with pytest.raises(JobCancelledError):
        await chunking_service._replace_chunks(stale, document, [])

    async with app.state.sessionmaker() as session:
        await session.execute(
            text("UPDATE documents SET extracted_text = 'new text' WHERE id = :d"),
            {"d": document.id},
        )
        await session.commit()
    assert await chunking_service._replace_chunks(ctx, document, []) is False
    assert (await status(client, pid, h))["total_chunks"] == before


async def test_similar_search_keeps_scanning_the_index_past_other_projects(
    client: httpx.AsyncClient, corpus, worker: Worker, app: FastAPI
) -> None:  # type: ignore[no-untyped-def]
    # Review A2-4: the HNSW index covers all projects; without iterative scans (off by default on
    # pgvector 0.8) it returns its first `ef_search` rows before the project filter.
    # covers: F-CHK-15
    pid, h, _ = corpus
    await run_chunking(client, worker, pid, h)
    async with app.state.sessionmaker() as session:
        await session.execute(text("SELECT CAST('[1]' AS vector)"))  # loads the extension
        await session.execute(text("SET LOCAL hnsw.iterative_scan = off"))
        hits, _ = await embedding_service.search_similar(
            session,
            uuid.UUID(pid),
            model_id="retrivex-hash-384",
            dim=384,
            vector=hash_embed("telescope galaxies", 384),
            limit=3,
        )
        setting = (await session.execute(text("SHOW hnsw.iterative_scan"))).scalar_one()
    assert len(hits) == 3 and setting == "strict_order"


class _CuttingEmbedder(_CountingEmbedder):
    """Reads only the first 100 characters of a text, like a local model with a token limit."""

    async def count_truncated(self, texts: list[str]) -> int:
        return sum(len(t) > 100 for t in texts)


async def test_chunks_longer_than_the_model_reads_are_counted(
    client: httpx.AsyncClient, corpus, worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:  # type: ignore[no-untyped-def]
    # Review A2-6.
    pid, h, _ = corpus
    result = await run_chunking(client, worker, pid, h)
    assert result["truncated_chunks"] == 0  # the hash embedder reads everything
    monkeypatch.setattr(
        chunking_service, "get_embedder", lambda model_id, settings: _CuttingEmbedder()
    )
    result = await run_chunking(client, worker, pid, h)  # nothing to do, and still counted
    page = (await client.get(f"{P}/{pid}/chunks", params={"per_page": 200}, headers=h)).json()
    long = sum(len(c["text"]) > 100 for c in page["items"])
    assert result["truncated_chunks"] == long > 0


async def test_chunk_status_reads_an_alias_as_the_catalogue_id(
    client: httpx.AsyncClient, corpus
) -> None:  # type: ignore[no-untyped-def]
    # Review A2-11.
    pid, h, _ = corpus
    assert (await status(client, pid, h, embedding_model="embed-v4"))["embedding_model"] == (
        "embed-v4.0"
    )


SAMPLE_PDF = Path(__file__).resolve().parents[3] / "samples/corpus/incident_report.pdf"


async def test_preview_of_a_document_matches_its_run(
    client: httpx.AsyncClient, signup, worker: Worker
) -> None:  # type: ignore[no-untyped-def]
    # Review A2-9: PDF headings, the file type and the embedding model of the run. covers: F-CHK-12
    h = await signup()
    pid = (await client.post(P, json={"name": "preview"}, headers=h)).json()["id"]
    upload = await client.post(
        f"{P}/{pid}/documents",
        files={"file": (SAMPLE_PDF.name, SAMPLE_PDF.read_bytes())},
        headers=h,
    )
    doc = upload.json()["id"]
    await worker.run_until_idle()
    config = {"method": "heading_based", "chunk_size": 1024, "overlap": 0}
    await run_chunking(
        client, worker, pid, h, {"config": config, "embedding_model": "retrivex-hash-768"}
    )
    stored = (await client.get(f"{D}/{doc}/chunks", headers=h)).json()["items"]

    url = "/api/v1/preview/chunking"
    preview = await client.post(url, json={"document_id": doc, "config": config}, headers=h)
    assert preview.status_code == 200, preview.text
    assert [(c["start"], c["end"]) for c in preview.json()["chunks"]] == [
        (c["start_char"], c["end_char"]) for c in stored
    ]
    semantic = await client.post(
        url, json={"document_id": doc, "config": {"method": "semantic"}}, headers=h
    )
    assert semantic.json()["embedding_model"] == "retrivex-hash-768"
    asked = await client.post(
        url,
        json={
            "text": "One. Two.",
            "config": {"method": "semantic"},
            "embedding_model": "retrivex-hash-768",
        },
        headers=h,
    )
    assert asked.json()["embedding_model"] == "retrivex-hash-768", asked.text

    for body in ({}, {"text": "x", "document_id": doc}):
        assert (await client.post(url, json=body, headers=h)).status_code == 422
    stranger = await signup("b@example.com")
    foreign = await client.post(url, json={"document_id": doc}, headers=stranger)
    assert foreign.status_code == 404


@pytest.mark.parametrize(
    ("setting", "method"),
    [("chunking_timeout_seconds", "recursive"), ("chunking_model_timeout_seconds", "semantic")],
)
async def test_a_document_over_the_chunking_limit_fails_alone(
    client: httpx.AsyncClient,
    worker: Worker,
    corpus,  # type: ignore[no-untyped-def]
    settings: Settings,
    setting: str,
    method: str,
) -> None:
    pid, headers, _ = corpus
    large = "The comet returns every few decades to the inner system. " * 4_000
    assert len(large) > compute.INLINE_MAX_CHARS
    resp = await client.post(
        f"{P}/{pid}/documents", files={"file": ("large.txt", large.encode())}, headers=headers
    )
    assert resp.status_code == 201, resp.text
    await worker.run_until_idle()
    # Plain strategies: only the large document goes to a child. Semantic: the deadline is for
    # every document, so it is one that the small ones cannot meet either.
    setattr(settings, setting, 1e-9)

    result = await run_chunking(client, worker, pid, headers, {"config": {"method": method}})

    files = {f["filename"]: f for f in result["files"]}
    failed = files["large.txt"]
    assert failed["status"] == "chunking_failed"
    assert "took longer than" in failed["error"]
    others = {f["status"] for name, f in files.items() if name != "large.txt"}
    assert others == ({"done"} if method == "recursive" else {"chunking_failed"})
