"""One user's waiting work must not take what others need: pooled database connections and the
quota lock (review B4, findings 1 and 2).

covers: F-DOC-01, F-DOC-04, F-DOC-05, X-BEN-01
"""

import asyncio
import io
import uuid
import zipfile
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import FileResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from retrivex import isolation
from retrivex.analysis import service as analysis_service
from retrivex.api import suggest
from retrivex.compute import INLINE_MAX_CHARS
from retrivex.config import Settings
from retrivex.ingest import processing, storage
from retrivex.jobs.worker import Worker
from retrivex.main import create_app
from retrivex.providers.embeddings.hash import HashEmbedder
from retrivex.providers.llm.fake import FakeLLM
from retrivex.services import chunking_service, ingestion

V = "/api/v1"
P = f"{V}/projects"
D = f"{V}/documents"
QUERY = "salted water rolling boil"
TEXT = (
    "Cooking notes. Bring a large pot of salted water to a rolling boil. "
    "Add the pasta and boil it for ten minutes, stirring occasionally. " * 8
)
ITEM = {"id": "q1", "group": "g", "question": "Which port?", "answer": "7420", "evidence": []}


@pytest.fixture
def upload_root(tmp_path: Path) -> Path:
    return tmp_path / "uploads"


@pytest.fixture
def settings(database_url: str, upload_root: Path) -> Settings:
    return Settings(
        database_url=database_url,
        environment="test",
        upload_dir=str(upload_root),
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
            processing.JOB_KIND: processing.process_document,
            chunking_service.JOB_KIND: chunking_service.run_project_chunking,
            analysis_service.JOB_KIND: analysis_service.analyze_project_job,
        },
    )


def stored_files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file()] if root.exists() else []


class Gate:
    """A step that waits until the test lets it go."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def pass_through(self) -> None:
        self.entered.set()
        await self.release.wait()


async def while_held(
    gate: Gate, request: Awaitable[httpx.Response], check: Callable[[], Awaitable[None]]
) -> httpx.Response:
    """Start `request`, run `check` once it waits at `gate`, then let it finish."""
    task = asyncio.ensure_future(request)
    try:
        waiting = asyncio.ensure_future(gate.entered.wait())
        await asyncio.wait({task, waiting}, timeout=20, return_when=asyncio.FIRST_COMPLETED)
        waiting.cancel()
        assert not task.done(), task.result().text
        assert gate.entered.is_set(), "the request never reached the gate"
        await check()
    finally:
        gate.release.set()
    return await asyncio.wait_for(task, 30)


@pytest.fixture
async def project(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
) -> AsyncIterator[tuple[str, dict[str, str]]]:
    """A chunked and embedded project: (id, headers)."""
    headers = await signup()
    pid = (await client.post(P, json={"name": "p"}, headers=headers)).json()["id"]
    sent = await client.post(
        f"{P}/{pid}/documents", files={"file": ("a.txt", TEXT.encode())}, headers=headers
    )
    assert sent.status_code == 201, sent.text
    await worker.run_until_idle()
    config = {"method": "recursive", "chunk_size": 200, "overlap": 20}
    queued = await client.post(f"{P}/{pid}/chunk", json={"config": config}, headers=headers)
    assert queued.status_code == 202, queued.text
    await worker.run_until_idle()
    yield pid, headers


# -- no connection while a slot or a model is waited for -----------------------------------------


@pytest.mark.parametrize("path", ["suggest/profile", "suggest/recommend"])
async def test_requests_waiting_for_a_compute_slot_hold_no_connection(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    app: FastAPI,
    settings: Settings,
    path: str,
) -> None:
    headers = await signup()
    body = {"text": "A sentence about ports and harbours. " * (INLINE_MAX_CHARS // 30)}
    size = settings.compute_max_concurrency
    taken = [isolation.slot("compute", size) for _ in range(size)]
    for held in taken:
        await held.__aenter__()
    requests = []
    try:
        requests = [
            asyncio.ensure_future(client.post(f"{V}/{path}", json=body, headers=headers))
            for _ in range(20)
        ]
        await asyncio.sleep(1.5)
        assert not any(r.done() for r in requests)
        assert app.state.engine.pool.checkedout() == 0
    finally:
        for held in taken:
            await held.__aexit__(None, None, None)
        for request in requests:
            request.cancel()
        await asyncio.gather(*requests, return_exceptions=True)


EVALUATE_ITEM = {"question": QUERY, "answer": "Boil it.", "context_chunks": [{"text": TEXT}]}
MODEL_ROUTES: list[tuple[str, str, dict[str, Any], str]] = [
    ("query", "{p}/query", {"query": QUERY}, "embed"),
    ("query-enriched", "{p}/query/enriched", {"query": QUERY}, "embed"),
    ("query-rerank", "{p}/query", {"query": QUERY, "rerank": {"method": "llm"}}, "llm"),
    ("query-expanded", "{p}/query", {"query": QUERY, "augmentation": "expansion"}, "llm"),
    ("sentence-window", "{p}/query", {"query": QUERY, "method": "sentence_window"}, "documents"),
    ("pipeline-test", "{p}/pipeline-test", {"query": QUERY}, "llm"),
    ("chunk-judge", "{p}/chunk-judge", {"query": QUERY, "chunks": [{"text": "a"}]}, "llm"),
    ("similar", "{p}/chunks/similar", {"text": QUERY}, "embed"),
    ("evaluate", f"{V}/evaluate/run", {**EVALUATE_ITEM, "metrics": ["faithfulness"]}, "llm"),
    (
        "evaluate-batch",
        f"{V}/evaluate/run/batch",
        {"items": [EVALUATE_ITEM], "metrics": ["faithfulness"]},
        "llm",
    ),
    ("chunk-quality", f"{V}/evaluate/chunk-quality", {"chunks": [{"text": TEXT}]}, "documents"),
    (
        "rerank",
        f"{V}/rerank",
        {"query": QUERY, "documents": [{"text": TEXT}], "method": "llm"},
        "llm",
    ),
]


@pytest.mark.parametrize(
    ("url", "body", "waits_for"),
    [case[1:] for case in MODEL_ROUTES],
    ids=[case[0] for case in MODEL_ROUTES],
)
async def test_requests_waiting_for_a_model_hold_no_connection(
    client: httpx.AsyncClient,
    app: FastAPI,
    project: tuple[str, dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    body: dict[str, Any],
    waits_for: str,
) -> None:
    pid, headers = project
    gate = Gate()

    if waits_for == "llm":

        class GatedLLM(FakeLLM):
            async def _complete(self, *args: Any, **kwargs: Any) -> Any:
                await gate.pass_through()
                return await super()._complete(*args, **kwargs)

        app.state.llm = GatedLLM()
    else:
        name = "embed_query" if waits_for == "embed" else "embed_documents"
        embed = getattr(HashEmbedder, name)

        async def gated(self: HashEmbedder, value: Any) -> Any:
            await gate.pass_through()
            return await embed(self, value)

        monkeypatch.setattr(HashEmbedder, name, gated)

    async def nothing_is_held() -> None:
        assert app.state.engine.pool.checkedout() == 0

    reply = await while_held(
        gate, client.post(url.format(p=f"{P}/{pid}"), json=body, headers=headers), nothing_is_held
    )
    assert reply.status_code == 200, reply.text


async def test_an_explanation_waiting_for_the_model_holds_no_connection(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = await signup()
    suggested = (
        await client.post(f"{V}/suggest/recommend", json={"text": TEXT}, headers=headers)
    ).json()
    gate = Gate()

    class GatedLLM(FakeLLM):
        async def _complete(self, *args: Any, **kwargs: Any) -> Any:
            await gate.pass_through()
            return await super()._complete(*args, **kwargs)

    monkeypatch.setattr(suggest, "get_llm", lambda settings: GatedLLM())

    async def nothing_is_held() -> None:
        assert app.state.engine.pool.checkedout() == 0

    body = {"profile": suggested["profile"], "recommendation": suggested["primary"]}
    reply = await while_held(
        gate, client.post(f"{V}/suggest/explain", json=body, headers=headers), nothing_is_held
    )
    assert reply.status_code == 200, reply.text


async def test_a_slow_download_holds_no_connection(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = await signup()
    sent = await client.post(D, files={"file": ("a.txt", b"text")}, headers=headers)
    gate = Gate()
    respond = FileResponse.__call__

    async def slow(self: FileResponse, *args: Any) -> None:
        await gate.pass_through()
        await respond(self, *args)

    monkeypatch.setattr(FileResponse, "__call__", slow)

    async def nothing_is_held() -> None:
        assert app.state.engine.pool.checkedout() == 0

    download = client.get(f"{D}/{sent.json()['id']}/content", headers=headers)
    reply = await while_held(gate, download, nothing_is_held)
    assert reply.content == b"text"


# -- the quota lock ------------------------------------------------------------------------------


async def test_an_upload_holds_neither_lock_nor_connection_while_files_are_written(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    app: FastAPI,
    upload_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = await signup()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name in ("a.txt", "slow.txt"):
            zf.writestr(name, TEXT)
    gate = Gate()
    store = storage.store_stream

    async def slow_store(*args: Any, **kwargs: Any) -> Any:
        if kwargs["original_filename"] == "slow.txt":
            await gate.pass_through()
        return await store(*args, **kwargs)

    monkeypatch.setattr(storage, "store_stream", slow_store)

    async def others_go_on() -> None:
        assert app.state.engine.pool.checkedout() == 0
        dataset = await asyncio.wait_for(
            client.post(f"{V}/datasets", json={"name": "d", "items": [ITEM]}, headers=headers), 10
        )
        assert dataset.status_code == 201, dataset.text
        other = await asyncio.wait_for(
            client.post(D, files={"file": ("b.txt", b"text")}, headers=headers), 10
        )
        assert other.status_code == 201, other.text

    zipped = client.post(f"{D}/zip", files={"file": ("z.zip", buffer.getvalue())}, headers=headers)
    reply = await while_held(gate, zipped, others_go_on)
    assert reply.status_code == 201, reply.text
    assert [d["original_filename"] for d in reply.json()["documents"]] == ["a.txt", "slow.txt"]
    assert len(stored_files(upload_root)) == 3


@pytest.fixture
async def locked(database_url: str) -> AsyncIterator[Callable[[str], Awaitable[None]]]:
    """Hold advisory locks from a connection of our own until the test ends."""
    engine = create_async_engine(database_url)
    async with engine.connect() as connection:

        async def lock(key: str) -> None:
            await connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": key}
            )

        yield lock
        await connection.rollback()
    await engine.dispose()


async def test_datasets_do_not_wait_for_the_document_lock(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    user_id_of,  # type: ignore[no-untyped-def]
    locked: Callable[[str], Awaitable[None]],
) -> None:
    headers = await signup()
    await locked(f"quota:{await user_id_of(headers)}")
    reply = await asyncio.wait_for(
        client.post(f"{V}/datasets", json={"name": "d", "items": [ITEM]}, headers=headers), 15
    )
    assert reply.status_code == 201, reply.text


@pytest.mark.parametrize("kind", ["upload", "batch", "dataset"])
async def test_a_lock_that_stays_busy_is_429(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    user_id_of,  # type: ignore[no-untyped-def]
    locked: Callable[[str], Awaitable[None]],
    upload_root: Path,
    kind: str,
) -> None:
    headers = await signup()
    uid = await user_id_of(headers)
    await locked(f"quota:{uid}")
    await locked(f"datasets:{uid}")
    if kind == "upload":
        request = client.post(D, files={"file": ("a.txt", b"text")}, headers=headers)
    elif kind == "batch":
        request = client.post(f"{D}/batch", files=[("files", ("a.txt", b"t"))], headers=headers)
    else:
        request = client.post(f"{V}/datasets", json={"name": "d", "items": [ITEM]}, headers=headers)
    reply = await asyncio.wait_for(request, 15)
    assert reply.status_code == 429, reply.text
    assert reply.json()["error"]["details"] == {"reason": "busy"}
    assert int(reply.headers["retry-after"]) > 0
    assert stored_files(upload_root) == []


async def test_a_batch_far_over_the_limit_stops_writing(
    database_url: str, upload_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(
        Settings(
            database_url=database_url,
            environment="test",
            upload_dir=str(upload_root),
            max_documents_per_user=3,
        )
    )
    written: list[Path] = []

    async def counting_open(path: Path, mode: str) -> Any:
        written.append(path)
        return await anyio.open_file(path, mode)

    monkeypatch.setattr(
        storage, "anyio", SimpleNamespace(open_file=counting_open, CancelScope=anyio.CancelScope)
    )
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            email = {"email": "a@example.com", "password": "password-123"}
            await client.post(f"{V}/auth/register", json=email)
            token = (await client.post(f"{V}/auth/login", json=email)).json()["access_token"]
            client.cookies.clear()
            reply = await client.post(
                f"{D}/batch",
                files=[("files", (f"{i}.txt", b"text")) for i in range(10)]
                + [("files", ("empty.txt", b""))],
                headers={"Authorization": f"Bearer {token}"},
            )
    finally:
        await app.state.engine.dispose()
    assert reply.status_code == 201, reply.text
    assert [d["original_filename"] for d in reply.json()["documents"]] == [
        "0.txt",
        "1.txt",
        "2.txt",
    ]
    assert [(f["filename"], f["reason"]) for f in reply.json()["failed"]] == [
        *((f"{i}.txt", "quota_exceeded") for i in range(3, 10)),
        ("empty.txt", "empty_file"),
    ]
    assert len(written) == 3
    assert len(stored_files(upload_root)) == 3


async def test_an_unexpected_error_while_rows_are_added_leaves_nothing(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    upload_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = await signup()
    enqueue = ingestion.enqueue_processing
    calls = 0

    async def fails_second(*args: Any) -> uuid.UUID:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("boom")
        return await enqueue(*args)

    monkeypatch.setattr(ingestion, "enqueue_processing", fails_second)
    reply = await client.post(
        f"{D}/batch",
        files=[("files", (name, b"text")) for name in ("a.txt", "b.txt", "c.txt")],
        headers=headers,
    )
    assert reply.status_code == 500, reply.text
    assert stored_files(upload_root) == []
    assert (await client.get(D, headers=headers)).json()["total"] == 0


# -- everything at once --------------------------------------------------------------------------


@pytest.mark.parametrize("round_", range(3))
async def test_upload_reprocess_analysis_and_delete_at_once_all_finish(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
    round_: int,
) -> None:
    """One user's upload, reprocess, analysis and deletion in one project, with the jobs they
    queue running at the same time. A lock order that differed between them would deadlock."""
    headers = await signup()
    pid = (await client.post(P, json={"name": "p"}, headers=headers)).json()["id"]
    ids: list[str] = []
    for i in range(8):  # more than are analysed inside the request
        sent = await client.post(
            f"{P}/{pid}/documents", files={"file": (f"{i}.txt", TEXT.encode())}, headers=headers
        )
        ids.append(sent.json()["id"])
    await worker.run_until_idle()

    async def work() -> int:
        # Two loops, as two worker processes would be; jobs keep arriving while they run.
        done = 0
        for _ in range(10):
            done += sum(await asyncio.gather(worker.run_until_idle(), worker.run_until_idle()))
            await asyncio.sleep(0.02)
        return done

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for i in range(20):
            zf.writestr(f"z{i}.txt", TEXT)
    working = asyncio.ensure_future(work())
    replies = await asyncio.wait_for(
        asyncio.gather(
            client.post(
                f"{P}/{pid}/documents/zip",
                files={"file": ("z.zip", buffer.getvalue())},
                headers=headers,
            ),
            client.post(f"{D}/{ids[0]}/reprocess", headers=headers),
            client.post(f"{P}/{pid}/analyze", headers=headers),
            client.delete(f"{D}/{ids[1]}", headers=headers),
            client.post(
                f"{P}/{pid}/documents", files={"file": ("u.txt", TEXT.encode())}, headers=headers
            ),
        ),
        60,
    )
    assert [r.status_code for r in replies] == [201, 202, 202, 200, 201], [r.text for r in replies]
    await asyncio.wait_for(working, 60)
    await worker.run_until_idle()

    jobs = (await client.get(f"{V}/jobs", params={"per_page": 100}, headers=headers)).json()
    assert {j["status"] for j in jobs["items"]} == {"completed"}, jobs["items"]
    listed = (await client.get(f"{P}/{pid}/documents?per_page=100", headers=headers)).json()
    assert listed["total"] == 28
    assert {d["status"] for d in listed["items"]} == {"ready"}
