"""Resource caps on extraction, one budget per analysis request, and damaged ZIP entries.

covers: F-DOC-04, F-DOC-07, F-DOC-08, F-ANL-05
"""

import io
import signal
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from hostile import (
    bad_utf8_name_zip,
    corrupt_zip,
    damaged_docx,
    deep_json,
    empty_entries_zip,
    indented_json,
    lying_zip,
    slow_pdf,
    unsupported_version_zip,
    wide_docx,
)
from retrivex.analysis import service as analysis_service
from retrivex.config import Settings
from retrivex.ingest import isolated
from retrivex.ingest.processing import JOB_KIND, process_document
from retrivex.jobs.worker import Worker
from retrivex.main import create_app

P = "/api/v1/projects"
D = "/api/v1/documents"
A = "/api/v1/analyze"


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    return Settings(
        database_url=database_url,
        environment="test",
        upload_dir=str(tmp_path / "uploads"),
        max_upload_size_mb=5,
        zip_max_total_mb=1,
        analyze_max_text_mb=1,
        extraction_timeout_seconds=2,
        extraction_request_timeout_seconds=3,
        extraction_max_output_mb=1,
        job_backoff_base_seconds=0,
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def worker(app: FastAPI, settings: Settings) -> Worker:
    return Worker(app.state.sessionmaker, settings, handlers={JOB_KIND: process_document})


@pytest.fixture
async def project(client: httpx.AsyncClient, signup) -> AsyncIterator[tuple[str, dict[str, str]]]:  # type: ignore[no-untyped-def]
    headers = await signup()
    created = await client.post(P, json={"name": "limits"}, headers=headers)
    yield created.json()["id"], headers


def make_zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buffer.getvalue()


def leftovers(settings: Settings) -> list[Path]:
    return [p for p in Path(settings.upload_dir).rglob("*") if p.is_file()]


async def corpus(
    client: httpx.AsyncClient, headers: dict[str, str], files: list[tuple[str, bytes]]
) -> httpx.Response:
    return await client.post(f"{A}/corpus", files=[("files", f) for f in files], headers=headers)


def outcomes(body: dict[str, Any]) -> dict[str, str | None]:
    return {f["filename"]: f.get("error") for f in body["files"]}


async def test_a_file_over_a_cap_fails_its_document_and_the_worker_carries_on(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]], worker: Worker
) -> None:
    pid, h = project
    ids = {}
    for name, data in (
        ("grid.pdf", slow_pdf()),
        ("wide.docx", wide_docx()),
        ("big.json", indented_json()),
        ("fine.txt", b"Still processed."),
    ):
        resp = await client.post(f"{P}/{pid}/documents", files={"file": (name, data)}, headers=h)
        assert resp.status_code == 201, resp.text
        ids[name] = resp.json()["id"]
    assert await worker.run_until_idle() == 4  # no retries
    got = {n: (await client.get(f"{D}/{i}", headers=h)).json() for n, i in ids.items()}
    for name, reason in (
        ("grid.pdf", "longer than 2 seconds"),
        ("wide.docx", "longer than 2 seconds"),
        ("big.json", "more than 1 MB of text"),
    ):
        assert got[name]["status"] == "failed", name
        assert reason in got[name]["error"], got[name]["error"]
    assert got["fine.txt"]["status"] == "ready"


async def test_analyze_holds_no_database_connection_while_extracting(
    client: httpx.AsyncClient,
    project: tuple[str, dict[str, str]],
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, h = project
    held: list[int] = []
    real = analysis_service.extract_isolated

    async def spy(*args: Any, **kwargs: Any) -> Any:
        held.append(app.state.engine.pool.checkedout())
        return await real(*args, **kwargs)

    monkeypatch.setattr(analysis_service, "extract_isolated", spy)
    one = await client.post(A, files={"file": ("a.txt", b"Some words here.")}, headers=h)
    assert one.status_code == 200, one.text
    assert (await corpus(client, h, [("b.txt", b"More words here.")])).status_code == 200
    assert held == [0, 0]


async def test_analyze_of_a_file_over_a_cap_is_422_with_the_reason(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]]
) -> None:
    _, h = project
    resp = await client.post(A, files={"file": ("grid.pdf", slow_pdf())}, headers=h)
    assert resp.status_code == 422
    assert resp.json()["error"]["details"]["reason"] == "extraction_limit"
    assert "longer than 2 seconds" in resp.json()["error"]["message"]


async def test_one_zip_budget_covers_every_archive_of_a_request(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]], settings: Settings
) -> None:
    _, h = project
    archive = make_zip({"a.txt": b"word " * (140 * 1024)})  # 700 KB; the budget is 1 MB
    assert (await corpus(client, h, [("one.zip", archive)])).status_code == 200
    resp = await corpus(client, h, [("one.zip", archive), ("two.zip", archive)])
    assert resp.status_code == 413
    assert resp.json()["error"]["details"]["reason"] == "zip_too_large"
    assert leftovers(settings) == []


async def test_one_text_budget_covers_every_file_of_a_request(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]]
) -> None:
    _, h = project
    text = b"word " * (140 * 1024)
    resp = await corpus(client, h, [("a.txt", text), ("b.txt", text)])
    assert resp.status_code == 200, resp.text
    errors = outcomes(resp.json())
    assert errors["a.txt"] is None
    assert "more than 1 MB of text" in str(errors["b.txt"])


async def test_one_extraction_time_budget_covers_every_file_of_a_request(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]]
) -> None:
    _, h = project
    grid = slow_pdf()
    files = [(f"{i}.pdf", grid) for i in range(4)]
    resp = await corpus(client, h, files)
    assert resp.status_code == 200, resp.text
    errors = list(outcomes(resp.json()).values())
    assert "longer than 2 seconds" in str(errors[0])
    assert all("this request's files" in str(e) for e in errors[1:]), errors


# bzip2 and LZMA entries are never read (below), so damage is only met in deflate and stored.
@pytest.mark.parametrize("compression", [zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED])
async def test_a_damaged_zip_entry_fails_alone(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]], compression: int
) -> None:
    pid, h = project
    data = corrupt_zip(compression)
    stored = await client.post(
        f"{P}/{pid}/documents/zip", files={"file": ("c.zip", data)}, headers=h
    )
    assert stored.status_code == 201, stored.text
    assert [d["original_filename"] for d in stored.json()["documents"]] == ["good.txt"]
    assert [(f["filename"], f["reason"]) for f in stored.json()["failed"]] == [
        ("bad.txt", "corrupt_entry")
    ]
    analysed = await corpus(client, h, [("c.zip", data)])
    assert analysed.status_code == 200, analysed.text
    errors = outcomes(analysed.json())
    assert errors["c.zip/good.txt"] is None
    assert errors["c.zip/bad.txt"] == "Entry is corrupt or cannot be read"


async def test_deeply_nested_json_fails_alone(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]]
) -> None:
    _, h = project
    archive = make_zip({"deep.json": deep_json(1200), "good.txt": b"This entry is fine."})
    resp = await corpus(client, h, [("n.zip", archive), ("deeper.json", deep_json())])
    assert resp.status_code == 200, resp.text
    errors = outcomes(resp.json())
    assert errors["n.zip/good.txt"] is None
    assert "nesting is too deep" in str(errors["n.zip/deep.json"])
    assert "nesting is too deep" in str(errors["deeper.json"])


async def test_importing_a_deeply_nested_dataset_line_is_400(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]]
) -> None:
    _, h = project
    resp = await client.post(
        "/api/v1/datasets/import",
        files={"file": ("d.jsonl", deep_json())},
        data={"name": "deep"},
        headers=h,
    )
    assert resp.status_code == 400, resp.text
    assert "line 1" in resp.json()["error"]["message"]


def zip_routes(project_id: str) -> tuple[str, str]:
    return f"{D}/zip", f"{P}/{project_id}/documents/zip"


@pytest.mark.parametrize("compression", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
async def test_bzip2_and_lzma_entries_are_reported_as_skipped(
    client: httpx.AsyncClient,
    project: tuple[str, dict[str, str]],
    settings: Settings,
    compression: int,
) -> None:
    pid, h = project
    data = lying_zip(compression)
    for url in zip_routes(pid):
        resp = await client.post(url, files={"file": ("c.zip", data)}, headers=h)
        assert resp.status_code == 422, resp.text  # nothing to ingest: same body in `details`
        body = resp.json()["error"]["details"]
        assert body["documents"] == [] and body["failed"] == []
        assert [(s["filename"], s["reason"]) for s in body["skipped"]] == [
            ("a.txt", "unsupported_compression")
        ]
    analysed = await corpus(client, h, [("c.zip", data)])
    assert analysed.status_code == 200, analysed.text
    assert "only stored and deflated" in str(outcomes(analysed.json())["c.zip/a.txt"])
    assert leftovers(settings) == []


async def test_too_many_entries_is_a_short_400(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]], settings: Settings
) -> None:
    pid, h = project
    data = empty_entries_zip(10_001, ".")
    responses = [
        await client.post(url, files={"file": ("many.zip", data)}, headers=h)
        for url in zip_routes(pid)
    ]
    responses.append(await corpus(client, h, [("many.zip", data)]))
    for resp in responses:
        assert resp.status_code == 400, resp.status_code
        assert resp.json()["error"]["details"] == {"reason": "too_many_entries"}
        assert len(resp.content) < 1000
    assert leftovers(settings) == []


async def test_a_long_skipped_list_is_cut_with_a_count(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]]
) -> None:
    pid, h = project
    data = empty_entries_zip(1500, ".")
    for url in zip_routes(pid):
        resp = await client.post(url, files={"file": ("many.zip", data)}, headers=h)
        assert resp.status_code == 422, resp.status_code  # nothing to ingest
        skipped = resp.json()["error"]["details"]["skipped"]
        assert len(skipped) == 1001
        assert skipped[-1] == {
            "filename": "many.zip",
            "reason": "more_skipped",
            "message": "500 more skipped entries are not listed",
        }


@pytest.mark.parametrize(
    "data",
    [unsupported_version_zip(), bad_utf8_name_zip(local_only=False)],
    ids=["version-9.9", "central-name"],
)
async def test_an_unreadable_zip_header_is_400(
    client: httpx.AsyncClient,
    project: tuple[str, dict[str, str]],
    settings: Settings,
    data: bytes,
) -> None:
    pid, h = project
    responses = [
        await client.post(url, files={"file": ("h.zip", data)}, headers=h)
        for url in zip_routes(pid)
    ]
    responses.append(await corpus(client, h, [("h.zip", data)]))
    for resp in responses:
        assert resp.status_code == 400, resp.text
        assert resp.json()["error"]["details"] == {"reason": "invalid_zip"}
    assert leftovers(settings) == []


async def test_a_bad_local_header_name_fails_that_entry_alone(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]]
) -> None:
    pid, h = project
    data = bad_utf8_name_zip(local_only=True)
    for url in zip_routes(pid):
        resp = await client.post(url, files={"file": ("h.zip", data)}, headers=h)
        assert resp.status_code == 201, resp.text
        assert [d["original_filename"] for d in resp.json()["documents"]] == ["good.txt"]
        assert [(f["filename"], f["reason"]) for f in resp.json()["failed"]] == [
            ("bq.txt", "corrupt_entry")
        ]


async def test_a_damaged_docx_fails_its_document_in_one_attempt(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]], worker: Worker
) -> None:
    pid, h = project
    ids = []
    for kind in ("xml", "deflate"):
        resp = await client.post(
            f"{P}/{pid}/documents",
            files={"file": (f"{kind}.docx", damaged_docx(kind))},
            headers=h,
        )
        assert resp.status_code == 201, resp.text
        ids.append(resp.json()["id"])
    assert await worker.run_until_idle() == 2  # no retries
    for document_id in ids:
        got = (await client.get(f"{D}/{document_id}", headers=h)).json()
        assert got["status"] == "failed"
        assert got["error"] == "The file is not a valid DOCX document"


@pytest.mark.parametrize("killed", [1, 99], ids=["once", "every-time"])
async def test_a_killed_extraction_is_retried_up_to_the_attempt_limit(
    client: httpx.AsyncClient,
    project: tuple[str, dict[str, str]],
    worker: Worker,
    monkeypatch: pytest.MonkeyPatch,
    killed: int,
) -> None:
    pid, h = project
    real = isolated._run
    runs: list[int] = []

    async def kill_first(*args: Any) -> tuple[int, bytes]:
        runs.append(1)
        if len(runs) <= killed:
            return -signal.SIGKILL, b""
        return await real(*args)

    monkeypatch.setattr(isolated, "_run", kill_first)
    created = await client.post(
        f"{P}/{pid}/documents", files={"file": ("a.txt", b"Good words.")}, headers=h
    )
    await worker.run_until_idle()
    got = (await client.get(f"{D}/{created.json()['id']}", headers=h)).json()
    if killed == 1:
        assert len(runs) == 2
        assert got["status"] == "ready"
    else:
        assert len(runs) == 3  # the job's max_attempts
        assert got["status"] == "failed"
        assert "ended from outside" in got["error"] and "memory limit" in got["error"]
