"""Review A7 against a real database: what the unit tests cannot show.

covers: X-BEN-01, X-BEN-03
"""

from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

import evalkit
from evalkit import P
from retrivex.config import Settings
from retrivex.jobs.worker import Worker
from retrivex.main import create_app

SWEEP = {
    "chunkers": [{"method": "recursive", "chunk_size": 512, "overlap": 50}],
    "retrievers": ["keyword"],
}


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return evalkit.make_settings(database_url, tmp_path / "uploads")


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def worker(app: FastAPI, settings: Settings) -> Worker:
    return evalkit.make_worker(app, settings)


# -- finding 1 ------------------------------------------------------------------------------------


async def test_one_user_cannot_queue_a_second_benchmark(
    client: httpx.AsyncClient,
    signup,  # type: ignore[no-untyped-def]
    worker: Worker,
) -> None:
    h = await signup()
    pid = await evalkit.make_project(client, h, worker, chunk=False)
    did = await evalkit.make_dataset(client, h, pid)
    other = await signup("b@example.com")
    other_pid = await evalkit.make_project(client, other, worker, chunk=False)
    other_did = await evalkit.make_dataset(client, other, other_pid)
    url = f"{P}/{pid}/benchmarks"
    body = {"dataset_id": did, "sweep": SWEEP}

    big = {**SWEEP, "retrievers": ["keyword"] * 201}
    refused = await client.post(url, json={**body, "sweep": big}, headers=h)
    assert refused.status_code == 422

    first = await client.post(url, json=body, headers=h)
    assert first.status_code == 202, first.text
    second = await client.post(url, json=body, headers=h)
    assert second.status_code == 409, second.text
    assert second.json()["error"]["details"]["id"] == first.json()["job_id"]

    # the limit is per user
    theirs = await client.post(
        f"{P}/{other_pid}/benchmarks",
        json={"dataset_id": other_did, "sweep": SWEEP},
        headers=other,
    )
    assert theirs.status_code == 202, theirs.text

    # a finished benchmark frees the slot, and so does a cancelled one
    await worker.run_until_idle()
    again = await client.post(url, json=body, headers=h)
    assert again.status_code == 202, again.text
    cancelled = await client.post(f"/api/v1/jobs/{again.json()['job_id']}/cancel", headers=h)
    assert cancelled.status_code == 200, cancelled.text
    assert (await client.post(url, json=body, headers=h)).status_code == 202
    await worker.run_until_idle()
