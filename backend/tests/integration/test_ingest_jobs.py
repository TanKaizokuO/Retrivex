"""Background processing, ZIP and folder ingestion, reprocess.

covers: F-DOC-04, F-DOC-05, F-DOC-06, F-DOC-07, F-DOC-08, F-ANL-01
"""

import io
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from retrivex.config import Settings
from retrivex.db.models.job import Job
from retrivex.ingest.processing import JOB_KIND, process_document
from retrivex.jobs.worker import Worker
from retrivex.main import create_app

P = "/api/v1/projects"
D = "/api/v1/documents"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "docs"


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def make_zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buffer.getvalue()


@pytest.fixture
def upload_root(tmp_path: Path) -> Path:
    return tmp_path / "uploads"


@pytest.fixture
def settings(database_url: str, upload_root: Path) -> Settings:
    return Settings(
        database_url=database_url,
        environment="test",
        upload_dir=str(upload_root),
        max_upload_size_mb=5,
        zip_max_total_mb=1,
        zip_max_entries=10,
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
    created = await client.post(P, json={"name": "ingest"}, headers=headers)
    yield created.json()["id"], headers


def stored_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


async def upload(
    client: httpx.AsyncClient, headers: dict[str, str], pid: str, name: str, body: bytes
) -> dict[str, Any]:
    resp = await client.post(f"{P}/{pid}/documents", files={"file": (name, body)}, headers=headers)
    assert resp.status_code == 201, resp.text
    return dict(resp.json())


async def detail(client: httpx.AsyncClient, headers: dict[str, str], doc_id: str) -> dict[str, Any]:
    resp = await client.get(f"{D}/{doc_id}", headers=headers)
    assert resp.status_code == 200, resp.text
    return dict(resp.json())


async def post_zip(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    pid: str | None,
    body: bytes,
    name: str = "bundle.zip",
) -> httpx.Response:
    url = f"{P}/{pid}/documents/zip" if pid else f"{D}/zip"
    return await client.post(url, files={"file": (name, body)}, headers=headers)


async def queued_jobs(app: FastAPI) -> list[Job]:
    async with app.state.sessionmaker() as session:
        rows = await session.execute(
            select(Job).where(Job.kind == JOB_KIND).order_by(Job.created_at)
        )
        return list(rows.scalars())


# -- upload enqueues, the worker processes ----------------------------------------------------


async def test_upload_enqueues_a_job_and_the_worker_makes_the_document_ready(
    client: httpx.AsyncClient,
    project: tuple[str, dict[str, str]],
    app: FastAPI,
    worker: Worker,
) -> None:
    # covers: F-DOC-08, F-DOC-06, F-ANL-01
    pid, h = project
    doc = await upload(client, h, pid, "report.pdf", fixture_bytes("report.pdf"))
    assert doc["status"] == "pending" and doc["is_processed"] is False
    jobs = await queued_jobs(app)
    assert [j.status for j in jobs] == ["queued"]
    assert jobs[0].payload == {"document_id": doc["id"]}

    assert await worker.run_until_idle() == 1
    done = await detail(client, h, doc["id"])
    assert done["status"] == "ready" and done["is_processed"] is True and done["error"] is None
    assert done["page_count"] == 2
    assert "\n" in done["extracted_text"]
    assert "| Metric | Baseline | Tuned |" in done["extracted_text"]
    meta = done["metadata"]
    assert [p["page"] for p in meta["pages"]] == [1, 2]
    assert meta["headings"][0]["text"] == "Quarterly Retrieval Report"
    assert meta["total_tables"] == 1 and meta["extractor"] == "pdfplumber"
    final = (await queued_jobs(app))[0]
    assert final.status == "completed" and final.result is not None
    assert final.result["status"] == "ready"


async def test_every_fixture_type_is_extracted(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]], worker: Worker
) -> None:
    # covers: F-DOC-07, F-DOC-08
    pid, h = project
    names = ["guide.docx", "notes.md", "code.py", "faq.txt"]
    ids = {n: (await upload(client, h, pid, n, fixture_bytes(n)))["id"] for n in names}
    assert await worker.run_until_idle() == 4
    texts = {n: (await detail(client, h, ids[n])) for n in names}
    assert all(d["status"] == "ready" for d in texts.values())
    assert texts["guide.docx"]["extracted_text"].startswith("# Retrivex Guide")
    assert texts["code.py"]["extracted_text"].startswith("# File: code.py\n\n")
    assert texts["notes.md"]["extracted_text"].startswith("# Meeting notes")
    assert texts["faq.txt"]["metadata"]["char_count"] > 0


async def test_corrupt_docx_gives_status_failed_with_an_error(
    client: httpx.AsyncClient,
    project: tuple[str, dict[str, str]],
    app: FastAPI,
    worker: Worker,
) -> None:
    # covers: F-DOC-07, F-DOC-08
    pid, h = project
    doc = await upload(client, h, pid, "broken.docx", b"PK\x03\x04" + b"\x00" * 40)
    await worker.run_until_idle()
    failed = await detail(client, h, doc["id"])
    assert failed["status"] == "failed" and failed["is_processed"] is False
    assert "not a valid DOCX" in failed["error"]
    assert failed["extracted_text"] is None
    job = (await queued_jobs(app))[0]
    assert job.status == "completed" and job.attempts == 1  # deterministic failure: no retry


async def test_invalid_json_and_scanned_pdf_fail_with_clear_errors(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]], worker: Worker
) -> None:
    # covers: F-DOC-07, F-DOC-06
    pid, h = project
    bad_json = await upload(client, h, pid, "data.json", b'{"a": nope}')
    scan = await upload(
        client, h, pid, "scan.pdf", b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<</Root 1 0 R>>\n"
    )
    await worker.run_until_idle()
    assert "Invalid JSON" in (await detail(client, h, bad_json["id"]))["error"]
    assert (await detail(client, h, scan["id"]))["status"] == "failed"


async def test_missing_stored_file_fails_without_marking_processed(
    client: httpx.AsyncClient,
    project: tuple[str, dict[str, str]],
    upload_root: Path,
    worker: Worker,
) -> None:
    # covers: F-DOC-08
    pid, h = project
    doc = await upload(client, h, pid, "faq.txt", fixture_bytes("faq.txt"))
    (stored,) = stored_files(upload_root)
    stored.unlink()
    await worker.run_until_idle()
    failed = await detail(client, h, doc["id"])
    assert failed["status"] == "failed" and failed["is_processed"] is False
    assert failed["error"] == "The stored file is missing"


async def test_reprocess_retries_a_failed_document(
    client: httpx.AsyncClient,
    project: tuple[str, dict[str, str]],
    upload_root: Path,
    worker: Worker,
) -> None:
    # covers: F-DOC-08
    pid, h = project
    doc = await upload(client, h, pid, "faq.txt", fixture_bytes("faq.txt"))
    (stored,) = stored_files(upload_root)
    original = stored.read_bytes()
    stored.unlink()
    await worker.run_until_idle()
    assert (await detail(client, h, doc["id"]))["status"] == "failed"

    stored.write_bytes(original)
    resp = await client.post(f"{D}/{doc['id']}/reprocess", headers=h)
    assert resp.status_code == 202 and "job_id" in resp.json()
    reset = await detail(client, h, doc["id"])
    assert reset["status"] == "pending" and reset["error"] is None
    await worker.run_until_idle()
    ready = await detail(client, h, doc["id"])
    assert ready["status"] == "ready" and ready["is_processed"] is True
    assert ready["extracted_text"].startswith("Q: What is a chunk?")

    # a ready document can be reprocessed too
    again = await client.post(f"{D}/{doc['id']}/reprocess", headers=h)
    assert again.status_code == 202
    await worker.run_until_idle()
    assert (await detail(client, h, doc["id"]))["status"] == "ready"


async def test_reprocess_of_a_foreign_or_unknown_document_is_404(
    client: httpx.AsyncClient,
    project: tuple[str, dict[str, str]],
    signup,  # type: ignore[no-untyped-def]
) -> None:
    pid, h = project
    doc = await upload(client, h, pid, "faq.txt", fixture_bytes("faq.txt"))
    other = await signup("other@example.com")
    assert (await client.post(f"{D}/{doc['id']}/reprocess", headers=other)).status_code == 404
    unknown = "00000000-0000-4000-8000-000000000000"
    assert (await client.post(f"{D}/{unknown}/reprocess", headers=h)).status_code == 404


async def test_a_document_deleted_before_processing_completes_the_job_quietly(
    client: httpx.AsyncClient,
    project: tuple[str, dict[str, str]],
    app: FastAPI,
    worker: Worker,
) -> None:
    pid, h = project
    doc = await upload(client, h, pid, "faq.txt", fixture_bytes("faq.txt"))
    assert (await client.delete(f"{D}/{doc['id']}", headers=h)).status_code == 200
    await worker.run_until_idle()
    job = (await queued_jobs(app))[0]
    assert job.status == "completed" and job.result == {
        "document_id": doc["id"],
        "status": "missing",
    }


async def test_standalone_upload_is_processed_too(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]], worker: Worker
) -> None:
    _, h = project
    resp = await client.post(D, files={"file": ("notes.md", fixture_bytes("notes.md"))}, headers=h)
    assert resp.status_code == 201
    await worker.run_until_idle()
    assert (await detail(client, h, resp.json()["id"]))["status"] == "ready"


# -- ZIP ---------------------------------------------------------------------------------------


async def test_zip_expands_members_and_reports_skipped_and_failed(
    client: httpx.AsyncClient,
    project: tuple[str, dict[str, str]],
    upload_root: Path,
    app: FastAPI,
    worker: Worker,
) -> None:
    # covers: F-DOC-04
    pid, h = project
    body = make_zip(
        {
            "docs/a.txt": b"alpha text",
            "docs/b.md": b"# beta",
            "docs/old.doc": b"binary",
            "docs/nul.txt": b"bad\x00bytes",
            "docs/fake.pdf": b"not a pdf",
            "__MACOSX/docs/._a.txt": b"x",
            ".hidden": b"x",
            "inner.zip": b"PK\x03\x04",
            "../evil.txt": b"x",
        }
    )
    resp = await post_zip(client, h, pid, body, "bundle.zip")
    assert resp.status_code == 201, resp.text
    out = resp.json()
    assert sorted(d["original_filename"] for d in out["documents"]) == ["a.txt", "b.md"]
    for doc in out["documents"]:
        assert doc["project_id"] == pid and doc["status"] == "pending"
        assert doc["metadata"]["source_zip"] == "bundle.zip"
        assert doc["metadata"]["zip_path"].startswith("docs/")
    failed = {f["filename"]: f["reason"] for f in out["failed"]}
    assert failed == {
        "docs/old.doc": "legacy_doc",
        "docs/nul.txt": "invalid_content",
        "docs/fake.pdf": "invalid_content",
    }
    skipped = {s["filename"]: s["reason"] for s in out["skipped"]}
    assert skipped == {
        "__MACOSX/docs/._a.txt": "macos_metadata",
        ".hidden": "hidden_file",
        "inner.zip": "nested_zip",
        "../evil.txt": "unsafe_path",
    }
    # the archive is not kept, only the two members; nothing escaped the upload root
    assert len(stored_files(upload_root)) == 2
    assert not list(upload_root.parent.glob("evil.txt"))
    assert len(await queued_jobs(app)) == 2
    project_detail = (await client.get(f"{P}/{pid}", headers=h)).json()
    assert project_detail["total_files"] == 2

    await worker.run_until_idle()
    listing = (await client.get(f"{P}/{pid}/documents", headers=h)).json()
    assert {d["status"] for d in listing["items"]} == {"ready"}


async def test_zip_entry_limit_reports_the_extra_entries(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]]
) -> None:
    # covers: F-DOC-04 (limit 10 in these tests; the default is 1000)
    pid, h = project
    resp = await post_zip(client, h, pid, make_zip({f"f{i:02d}.txt": b"x" for i in range(12)}))
    assert resp.status_code == 201
    out = resp.json()
    assert len(out["documents"]) == 10
    assert [(s["filename"], s["reason"]) for s in out["skipped"]] == [
        ("f10.txt", "entry_limit"),
        ("f11.txt", "entry_limit"),
    ]


async def test_zip_over_the_total_size_limit_is_rejected_and_nothing_is_kept(
    client: httpx.AsyncClient,
    project: tuple[str, dict[str, str]],
    upload_root: Path,
    app: FastAPI,
) -> None:
    # covers: F-DOC-04
    pid, h = project
    body = make_zip({"a.txt": b"a" * (700 * 1024), "b.txt": b"b" * (700 * 1024)})
    resp = await post_zip(client, h, pid, body)
    assert resp.status_code == 413
    assert resp.json()["error"]["details"]["reason"] == "zip_too_large"
    assert stored_files(upload_root) == []
    assert await queued_jobs(app) == []
    assert (await client.get(f"{P}/{pid}/documents", headers=h)).json()["total"] == 0


async def test_zip_errors(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]], upload_root: Path
) -> None:
    # covers: F-DOC-04
    pid, h = project
    not_named_zip = await post_zip(client, h, pid, make_zip({"a.txt": b"x"}), "bundle.txt")
    assert not_named_zip.status_code == 400
    standalone_bad = await post_zip(client, h, None, make_zip({"a.txt": b"x"}), "bundle.rar")
    assert standalone_bad.status_code == 400
    corrupt = await post_zip(client, h, pid, b"PK\x03\x04" + b"\x00" * 50)
    assert corrupt.status_code == 400
    assert corrupt.json()["error"]["details"]["reason"] == "invalid_zip"
    fake = await post_zip(client, h, pid, b"definitely not a zip")
    assert fake.status_code == 400
    assert stored_files(upload_root) == []
    unknown = "00000000-0000-4000-8000-000000000000"
    assert (await post_zip(client, h, unknown, make_zip({"a.txt": b"x"}))).status_code == 404


async def test_zip_where_nothing_can_be_ingested_is_422_with_the_report(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]]
) -> None:
    # covers: F-DOC-04
    pid, h = project
    resp = await post_zip(client, h, pid, make_zip({"old.doc": b"x", ".hidden": b"x"}))
    assert resp.status_code == 422
    details = resp.json()["error"]["details"]
    assert details["documents"] == []
    assert [f["reason"] for f in details["failed"]] == ["legacy_doc"]
    assert [s["reason"] for s in details["skipped"]] == ["hidden_file"]


async def test_standalone_zip_has_no_project(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]]
) -> None:
    # covers: F-DOC-04
    _, h = project
    resp = await post_zip(client, h, None, make_zip({"a.txt": b"x", "b.txt": b"y"}))
    assert resp.status_code == 201
    assert {d["project_id"] for d in resp.json()["documents"]} == {None}


async def test_zip_into_a_foreign_project_is_404(
    client: httpx.AsyncClient,
    project: tuple[str, dict[str, str]],
    signup,  # type: ignore[no-untyped-def]
) -> None:
    pid, _ = project
    other = await signup("other@example.com")
    assert (await post_zip(client, other, pid, make_zip({"a.txt": b"x"}))).status_code == 404


# -- folder / batch ----------------------------------------------------------------------------


async def test_batch_reports_the_failed_file_and_stores_the_rest(
    client: httpx.AsyncClient,
    project: tuple[str, dict[str, str]],
    upload_root: Path,
    worker: Worker,
) -> None:
    # covers: F-DOC-05
    pid, h = project
    files = [("files", (f"f{i}.txt", f"text {i}".encode())) for i in range(4)] + [
        ("files", ("bad.pdf", b"not a pdf"))
    ]
    resp = await client.post(f"{P}/{pid}/documents/batch", files=files, headers=h)
    assert resp.status_code == 201, resp.text
    out = resp.json()
    assert len(out["documents"]) == 4
    assert [(f["filename"], f["reason"]) for f in out["failed"]] == [("bad.pdf", "invalid_content")]
    assert out["skipped"] == []
    assert len(stored_files(upload_root)) == 4
    assert (await client.get(f"{P}/{pid}", headers=h)).json()["total_files"] == 4
    assert await worker.run_until_idle() == 4


async def test_batch_with_only_failures_is_422_and_unknown_project_is_404(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]]
) -> None:
    # covers: F-DOC-05
    pid, h = project
    resp = await client.post(
        f"{P}/{pid}/documents/batch",
        files=[("files", ("a.doc", b"x")), ("files", ("b.pdf", b"nope"))],
        headers=h,
    )
    assert resp.status_code == 422
    assert [f["filename"] for f in resp.json()["error"]["details"]["failed"]] == ["a.doc", "b.pdf"]
    unknown = "00000000-0000-4000-8000-000000000000"
    missing = await client.post(
        f"{P}/{unknown}/documents/batch", files=[("files", ("a.txt", b"x"))], headers=h
    )
    assert missing.status_code == 404


async def test_standalone_batch_and_batch_without_auth(
    client: httpx.AsyncClient, project: tuple[str, dict[str, str]]
) -> None:
    _, h = project
    ok = await client.post(
        f"{D}/batch", files=[("files", ("a.txt", b"x")), ("files", ("b.txt", b"y"))], headers=h
    )
    assert ok.status_code == 201 and len(ok.json()["documents"]) == 2
    anonymous = await client.post(f"{D}/batch", files=[("files", ("a.txt", b"x"))])
    assert anonymous.status_code == 401
