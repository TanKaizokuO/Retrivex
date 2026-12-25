"""What one user may keep: storage, documents and datasets.

covers: F-DOC-01, F-DOC-04, F-DOC-05, X-BEN-01
"""

import asyncio
import io
import json
import secrets
import uuid
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import update

from retrivex.config import Settings
from retrivex.db.models.document import Document
from retrivex.main import create_app
from retrivex.services import quota

D = "/api/v1/documents"
DATASETS = "/api/v1/datasets"
KB = 1024
ITEM = {"id": "q1", "group": "g", "question": "Which port?", "answer": "7420", "evidence": []}


@pytest.fixture
def upload_root(tmp_path: Path) -> Path:
    return tmp_path / "uploads"


@pytest.fixture
def app(database_url: str, upload_root: Path) -> FastAPI:
    return create_app(
        Settings(
            database_url=database_url,
            environment="test",
            upload_dir=str(upload_root),
            max_storage_mb_per_user=1,
            max_documents_per_user=4,
            max_datasets_per_user=2,
        )
    )


def stored_files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file()] if root.exists() else []


def text_file(size: int) -> bytes:
    return b"x" * size


async def upload(
    client: httpx.AsyncClient, headers: dict[str, str], size: int, name: str = "a.txt"
) -> httpx.Response:
    return await client.post(D, files={"file": (name, text_file(size))}, headers=headers)


def assert_refused(response: httpx.Response) -> None:
    assert response.status_code == 413, response.text
    assert response.json()["error"]["details"]["reason"] == "quota_exceeded"


async def test_an_upload_past_the_storage_limit_stores_nothing(
    client: httpx.AsyncClient, signup: Any, upload_root: Path
) -> None:
    headers = await signup()
    first = await upload(client, headers, 700 * KB)
    assert first.status_code == 201, first.text

    over = await upload(client, headers, 400 * KB)
    assert_refused(over)
    assert "1 MB" in over.json()["error"]["message"]
    assert len(stored_files(upload_root)) == 1
    assert (await client.get(D, headers=headers)).json()["total"] == 1

    # deleting frees the space
    assert (await client.delete(f"{D}/{first.json()['id']}", headers=headers)).status_code == 200
    assert (await upload(client, headers, 400 * KB)).status_code == 201


async def test_the_limit_is_per_user(client: httpx.AsyncClient, signup: Any) -> None:
    full = await signup()
    assert (await upload(client, full, 1024 * KB)).status_code == 201
    assert_refused(await upload(client, full, 1))
    other = await signup("b@example.com")
    assert (await upload(client, other, 700 * KB)).status_code == 201


async def test_a_user_at_the_limit_is_refused_before_the_upload_is_read(
    client: httpx.AsyncClient, signup: Any
) -> None:
    headers = await signup()
    assert (await upload(client, headers, 1024 * KB)).status_code == 201
    refused = await upload(client, headers, 1)
    assert_refused(refused)
    assert refused.headers["connection"] == "close"


async def test_extracted_text_counts(client: httpx.AsyncClient, signup: Any, app: FastAPI) -> None:
    headers = await signup()
    small = await upload(client, headers, 1)
    assert small.status_code == 201
    async with app.state.sessionmaker() as session:
        await session.execute(
            update(Document)
            .where(Document.id == uuid.UUID(small.json()["id"]))
            .values(extracted_text=secrets.token_urlsafe(900 * KB))  # does not compress away
        )
        await session.commit()
    assert_refused(await upload(client, headers, 1))


async def test_the_document_count_is_limited_per_file_of_a_batch(
    client: httpx.AsyncClient, signup: Any, upload_root: Path
) -> None:
    headers = await signup()
    for name in ("a.txt", "b.txt", "c.txt"):
        assert (await upload(client, headers, 10, name)).status_code == 201
    batch = await client.post(
        f"{D}/batch",
        files=[("files", (name, b"text")) for name in ("d.txt", "e.txt")],
        headers=headers,
    )
    assert batch.status_code == 201, batch.text
    assert [d["original_filename"] for d in batch.json()["documents"]] == ["d.txt"]
    assert [(f["filename"], f["reason"]) for f in batch.json()["failed"]] == [
        ("e.txt", "quota_exceeded")
    ]
    assert len(stored_files(upload_root)) == 4
    assert_refused(await upload(client, headers, 1))


async def test_a_zip_stops_at_the_storage_limit(
    client: httpx.AsyncClient, signup: Any, upload_root: Path
) -> None:
    headers = await signup()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in ("a.txt", "b.txt", "c.txt"):
            archive.writestr(name, text_file(400 * KB))
    resp = await client.post(
        f"{D}/zip", files={"file": ("all.zip", buffer.getvalue())}, headers=headers
    )
    assert resp.status_code == 201, resp.text
    assert len(resp.json()["documents"]) == 2
    assert [f["reason"] for f in resp.json()["failed"]] == ["quota_exceeded"]
    assert len(stored_files(upload_root)) == 2  # neither the refused member nor the archive


async def test_two_uploads_at_once_cannot_both_take_the_last_space(
    client: httpx.AsyncClient,
    signup: Any,
    upload_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = await signup()
    measure = quota.usage

    async def slow_usage(*args: Any) -> quota.Usage:
        used = await measure(*args)
        await asyncio.sleep(0.3)  # without the lock both would now admit their file
        return used

    monkeypatch.setattr(quota, "usage", slow_usage)
    replies = await asyncio.gather(
        upload(client, headers, 700 * KB, "a.txt"), upload(client, headers, 700 * KB, "b.txt")
    )
    assert sorted(r.status_code for r in replies) == [201, 413]
    assert len(stored_files(upload_root)) == 1


# -- datasets -------------------------------------------------------


async def create(client: httpx.AsyncClient, headers: dict[str, str]) -> httpx.Response:
    return await client.post(DATASETS, json={"name": "d", "items": [ITEM]}, headers=headers)


def assert_dataset_limit(response: httpx.Response) -> None:
    assert response.status_code == 409, response.text
    assert response.json()["error"]["details"] == {"reason": "dataset_limit"}


async def test_datasets_are_limited(client: httpx.AsyncClient, signup: Any) -> None:
    headers = await signup()
    first = await create(client, headers)
    assert first.status_code == 201, first.text
    assert (await create(client, headers)).status_code == 201
    assert_dataset_limit(await create(client, headers))

    imported = await client.post(
        f"{DATASETS}/import",
        files={"file": ("g.jsonl", json.dumps(ITEM).encode())},
        data={"name": "imported"},
        headers=headers,
    )
    assert_dataset_limit(imported)

    project = await client.post("/api/v1/projects", json={"name": "p"}, headers=headers)
    synthesize = await client.post(
        f"/api/v1/projects/{project.json()['id']}/datasets/synthesize", json={}, headers=headers
    )
    assert_dataset_limit(synthesize)

    await client.delete(f"{DATASETS}/{first.json()['id']}", headers=headers)
    assert (await create(client, headers)).status_code == 201


async def test_two_datasets_at_once_cannot_both_take_the_last_place(
    client: httpx.AsyncClient, signup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = await signup()
    assert (await create(client, headers)).status_code == 201
    count = quota.require_dataset_room

    async def slow_count(*args: Any) -> None:
        await count(*args)
        await asyncio.sleep(0.2)

    monkeypatch.setattr(quota, "require_dataset_room", slow_count)
    replies = await asyncio.gather(*(create(client, headers) for _ in range(4)))
    assert sorted(r.status_code for r in replies) == [201, 409, 409, 409]
