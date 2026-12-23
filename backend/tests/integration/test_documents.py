"""Document upload, storage, CRUD and project counters.

covers: F-DOC-01, F-DOC-02, F-DOC-03, F-DOC-09, F-DOC-10, F-PRJ-02
"""

import re
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from retrivex.config import Settings
from retrivex.main import create_app

P = "/api/v1/projects"
D = "/api/v1/documents"
PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n"
DOCX = b"PK\x03\x04" + b"\x00" * 30


@pytest.fixture
def upload_root(tmp_path: Path) -> Path:
    return tmp_path / "uploads"


@pytest.fixture
def app(database_url: str, upload_root: Path) -> FastAPI:
    # 1 MB limit keeps the oversize test small; uploads go to a per-test directory.
    return create_app(
        Settings(
            database_url=database_url,
            environment="test",
            upload_dir=str(upload_root),
            max_upload_size_mb=1,
        )
    )


@pytest.fixture
async def project_id(
    client: httpx.AsyncClient, signup
) -> AsyncIterator[tuple[str, dict[str, str]]]:  # type: ignore[no-untyped-def]
    headers = await signup()
    created = await client.post(P, json={"name": "docs"}, headers=headers)
    yield created.json()["id"], headers


def stored_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


def all_names(root: Path) -> set[str]:
    return {p.name for p in root.rglob("*")} if root.exists() else set()


async def upload(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    name: str,
    body: bytes,
    *,
    project: str | None = None,
    url: str | None = None,
) -> httpx.Response:
    target = url or (f"{P}/{project}/documents" if project else D)
    return await client.post(target, files={"file": (name, body)}, headers=headers)


async def test_project_upload_records_pending_document(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]], upload_root: Path
) -> None:
    pid, h = project_id
    resp = await upload(client, h, "../Report.PDF", PDF, project=pid)
    assert resp.status_code == 201, resp.text
    doc = resp.json()
    assert doc["project_id"] == pid
    assert doc["original_filename"] == "Report.PDF"
    assert re.fullmatch(r"[0-9a-f]{32}\.pdf", doc["filename"])
    assert doc["file_type"] == "pdf" and doc["file_size_bytes"] == len(PDF)
    assert doc["status"] == "pending" and doc["is_processed"] is False
    assert doc["error"] is None and doc["page_count"] is None
    assert doc["chunk_count"] == 0 and doc["metadata"] == {}
    assert len(doc["sha256"]) == 64
    assert doc["created_at"].endswith(("Z", "+00:00"))

    files = stored_files(upload_root)
    assert len(files) == 1 and files[0].name == doc["filename"]
    assert files[0].read_bytes() == PDF
    assert files[0].parent.name == pid  # <root>/<owner>/<project>/<stored name>


async def test_standalone_upload_has_no_project_and_can_join_one(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]], upload_root: Path
) -> None:
    pid, h = project_id
    solo = await upload(client, h, "notes.md", b"# hi\n")
    assert solo.status_code == 201 and solo.json()["project_id"] is None
    assert stored_files(upload_root)[0].parent.name == "standalone"
    joined = await client.post(
        D, params={"project_id": pid}, files={"file": ("a.txt", b"abc")}, headers=h
    )
    assert joined.status_code == 201 and joined.json()["project_id"] == pid
    assert (await client.get(f"{P}/{pid}", headers=h)).json()["total_files"] == 1
    unknown = await client.post(
        D, params={"project_id": str(uuid.uuid4())}, files={"file": ("a.txt", b"abc")}, headers=h
    )
    assert unknown.status_code == 404


async def test_fake_pdf_is_rejected_and_nothing_is_stored(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]], upload_root: Path
) -> None:
    pid, h = project_id
    resp = await upload(
        client, h, "fake.pdf", b"this is plain text pretending to be a pdf", project=pid
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["details"]["reason"] == "invalid_content"
    assert (await upload(client, h, "fake.zip", b"nope", project=pid)).status_code == 400
    assert (await upload(client, h, "fake.docx", b"%PDF-1.4", project=pid)).status_code == 400
    assert (await upload(client, h, "bin.txt", b"a\x00b", project=pid)).status_code == 400
    assert stored_files(upload_root) == []
    assert (await client.get(f"{P}/{pid}/documents", headers=h)).json()["total"] == 0


async def test_oversize_upload_is_413_and_leaves_no_file(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]], upload_root: Path
) -> None:
    pid, h = project_id
    ok = await upload(client, h, "edge.bin", b"x" * (1024 * 1024), project=pid)
    assert ok.status_code == 201
    big = await upload(client, h, "big.bin", b"x" * (1024 * 1024 + 1), project=pid)
    assert big.status_code == 413
    assert big.json()["error"]["details"]["reason"] == "file_too_large"
    assert len(stored_files(upload_root)) == 1  # only the one that fit


async def test_legacy_doc_is_415(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]], upload_root: Path
) -> None:
    pid, h = project_id
    resp = await upload(client, h, "old.DOC", b"\xd0\xcf\x11\xe0 legacy", project=pid)
    assert resp.status_code == 415
    assert resp.json()["error"]["message"] == "Legacy .doc is not supported; save as .docx"
    assert stored_files(upload_root) == []


async def test_missing_or_empty_filename_is_400(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]]
) -> None:
    pid, h = project_id
    resp = await client.post(
        f"{P}/{pid}/documents", files={"file": ("", b"abc", "text/plain")}, headers=h
    )
    assert resp.status_code in (400, 422)
    if resp.status_code == 400:
        assert resp.json()["error"]["message"] == "Filename is required"
    dots = await upload(client, h, "..", b"abc", project=pid)
    assert dots.status_code == 400 and dots.json()["error"]["message"] == "Filename is required"
    nofile = await client.post(f"{P}/{pid}/documents", headers=h)
    assert nofile.status_code == 422


async def test_unknown_extension_is_accepted_as_unknown(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]]
) -> None:
    pid, h = project_id
    resp = await upload(client, h, "data.bin", b"\x00\x01\x02", project=pid)
    assert resp.status_code == 201 and resp.json()["file_type"] == "unknown"


async def test_empty_file_is_400(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]]
) -> None:
    pid, h = project_id
    resp = await upload(client, h, "empty.txt", b"", project=pid)
    assert resp.status_code == 400
    assert resp.json()["error"]["details"]["reason"] == "empty_file"


async def test_detail_hides_the_server_path_and_has_extracted_text(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]], upload_root: Path
) -> None:
    pid, h = project_id
    doc = (await upload(client, h, "a.txt", b"hello", project=pid)).json()
    detail = await client.get(f"{D}/{doc['id']}", headers=h)
    assert detail.status_code == 200
    body = detail.json()
    assert "file_path" not in body and "extracted_text" in body and body["extracted_text"] is None
    text = detail.text
    assert str(upload_root) not in text and "file_path" not in text
    listing = (await client.get(D, headers=h)).json()["items"][0]
    assert "file_path" not in listing and "extracted_text" not in listing
    project = (await client.get(f"{P}/{pid}", headers=h)).json()
    assert "file_path" not in project["files"][0]
    assert str(upload_root) not in (await client.get(f"{P}/{pid}", headers=h)).text


async def test_content_download_and_content_types(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]]
) -> None:
    pid, h = project_id
    pdf = (await upload(client, h, "r.pdf", PDF, project=pid)).json()
    txt = (await upload(client, h, "n.txt", b"plain text", project=pid)).json()
    got_pdf = await client.get(f"{D}/{pdf['id']}/content", headers=h)
    assert got_pdf.status_code == 200 and got_pdf.content == PDF
    assert got_pdf.headers["content-type"] == "application/pdf"
    assert 'filename="r.pdf"' in got_pdf.headers["content-disposition"]
    assert got_pdf.headers["x-content-type-options"] == "nosniff"
    got_txt = await client.get(f"{D}/{txt['id']}/content", headers=h)
    assert got_txt.content == b"plain text"
    assert got_txt.headers["content-type"] == "application/octet-stream"


async def test_content_of_a_missing_stored_file_is_404(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]], upload_root: Path
) -> None:
    pid, h = project_id
    doc = (await upload(client, h, "a.txt", b"hello", project=pid)).json()
    stored_files(upload_root)[0].unlink()
    resp = await client.get(f"{D}/{doc['id']}/content", headers=h)
    assert resp.status_code == 404
    assert resp.json()["error"]["details"]["resource"] == "document_file"


async def test_list_filter_order_and_pagination(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]]
) -> None:
    pid, h = project_id
    for name, body in (("a.pdf", PDF), ("b.txt", b"b"), ("c.pdf", PDF), ("d.md", b"d")):
        assert (await upload(client, h, name, body, project=pid)).status_code == 201
    allp = (await client.get(D, headers=h)).json()
    assert allp["total"] == 4 and [i["original_filename"] for i in allp["items"]] == [
        "d.md",
        "c.pdf",
        "b.txt",
        "a.pdf",
    ]
    pdfs = (await client.get(D, params={"file_type": "pdf"}, headers=h)).json()
    assert pdfs["total"] == 2 and {i["file_type"] for i in pdfs["items"]} == {"pdf"}
    assert [i["original_filename"] for i in pdfs["items"]] == ["c.pdf", "a.pdf"]
    page2 = (await client.get(D, params={"per_page": 3, "page": 2}, headers=h)).json()
    assert (page2["total"], page2["page"], page2["per_page"]) == (4, 2, 3)
    assert [i["original_filename"] for i in page2["items"]] == ["a.pdf"]
    assert (await client.get(D, params={"per_page": 101}, headers=h)).status_code == 422
    assert (await client.get(D, params={"page": 0}, headers=h)).status_code == 422
    scoped = (
        await client.get(f"{P}/{pid}/documents", params={"file_type": "md"}, headers=h)
    ).json()
    assert scoped["total"] == 1 and scoped["items"][0]["original_filename"] == "d.md"
    assert all("chunk_count" in i for i in allp["items"])


async def test_project_counters_follow_uploads_and_deletes(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]], upload_root: Path
) -> None:
    pid, h = project_id
    a = (await upload(client, h, "a.pdf", PDF, project=pid)).json()
    b = (await upload(client, h, "b.pdf", PDF, project=pid)).json()
    c = (await upload(client, h, "c.txt", b"c", project=pid)).json()
    project = (await client.get(f"{P}/{pid}", headers=h)).json()
    assert project["total_files"] == 3 and project["dominant_doc_type"] == "pdf"
    assert [f["id"] for f in project["files"]] == [c["id"], b["id"], a["id"]]
    assert {"filename", "original_filename", "file_type", "file_size_bytes", "is_processed"} <= set(
        project["files"][0]
    )
    listed = (await client.get(P, headers=h)).json()["items"][0]
    assert listed["total_files"] == 3 and listed["dominant_doc_type"] == "pdf"

    assert (await client.delete(f"{D}/{a['id']}", headers=h)).status_code == 200
    assert (await client.delete(f"{D}/{b['id']}", headers=h)).status_code == 200
    project = (await client.get(f"{P}/{pid}", headers=h)).json()
    assert project["total_files"] == 1 and project["dominant_doc_type"] == "txt"
    assert project["total_chunks"] == 0
    assert (await client.delete(f"{D}/{c['id']}", headers=h)).status_code == 200
    project = (await client.get(f"{P}/{pid}", headers=h)).json()
    assert project["total_files"] == 0 and project["dominant_doc_type"] is None
    assert project["files"] == []
    assert stored_files(upload_root) == []


async def test_delete_document_removes_the_stored_file(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]], upload_root: Path
) -> None:
    pid, h = project_id
    doc = (await upload(client, h, "a.txt", b"hello", project=pid)).json()
    path = stored_files(upload_root)[0]
    assert path.exists()
    resp = await client.delete(f"{D}/{doc['id']}", headers=h)
    assert resp.status_code == 200 and resp.json()["message"]
    assert not path.exists()
    assert (await client.get(f"{D}/{doc['id']}", headers=h)).status_code == 404
    assert (await client.delete(f"{D}/{doc['id']}", headers=h)).status_code == 404
    assert (await client.delete(f"{D}/{uuid.uuid4()}", headers=h)).status_code == 404


async def test_remove_from_project_deletes_document_and_file(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]], upload_root: Path
) -> None:
    pid, h = project_id
    other = (await client.post(P, json={"name": "other"}, headers=h)).json()["id"]
    mine = (await upload(client, h, "a.txt", b"mine", project=pid)).json()
    theirs = (await upload(client, h, "b.txt", b"theirs", project=other)).json()
    # a document of another project is a 404 through this project
    wrong = await client.delete(f"{P}/{pid}/files/{theirs['id']}", headers=h)
    assert wrong.status_code == 404
    assert (await client.get(f"{D}/{theirs['id']}", headers=h)).status_code == 200
    assert (await client.delete(f"{P}/{pid}/files/not-a-uuid", headers=h)).status_code == 422
    assert (
        await client.delete(f"{P}/{uuid.uuid4()}/files/{mine['id']}", headers=h)
    ).status_code == 404

    ok = await client.delete(f"{P}/{pid}/files/{mine['id']}", headers=h)
    assert ok.status_code == 200
    assert (await client.get(f"{D}/{mine['id']}", headers=h)).status_code == 404
    assert (await client.get(f"{P}/{pid}", headers=h)).json()["total_files"] == 0
    assert (await client.get(f"{P}/{other}", headers=h)).json()["total_files"] == 1
    assert [p.name for p in stored_files(upload_root)] == [theirs["filename"]]


async def test_deleting_a_project_removes_documents_and_stored_files(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]], upload_root: Path
) -> None:
    pid, h = project_id
    keep_project = (await client.post(P, json={"name": "keep"}, headers=h)).json()["id"]
    for name in ("a.txt", "b.pdf"):
        body = PDF if name.endswith("pdf") else b"x"
        assert (await upload(client, h, name, body, project=pid)).status_code == 201
    kept = (await upload(client, h, "k.txt", b"keep me", project=keep_project)).json()
    standalone = (await upload(client, h, "s.txt", b"solo")).json()
    assert len(stored_files(upload_root)) == 4

    assert (await client.delete(f"{P}/{pid}", headers=h)).status_code == 200
    assert sorted(p.name for p in stored_files(upload_root)) == sorted(
        [kept["filename"], standalone["filename"]]
    )
    assert pid not in all_names(upload_root)  # project directory gone
    assert (await client.get(D, headers=h)).json()["total"] == 2
    assert (await client.get(f"{P}/{pid}/documents", headers=h)).status_code == 404


async def test_other_users_documents_are_404(
    client: httpx.AsyncClient,
    project_id: tuple[str, dict[str, str]],
    signup,
    upload_root: Path,  # type: ignore[no-untyped-def]
) -> None:
    pid, alice = project_id
    bob = await signup("bob@example.com")
    doc = (await upload(client, alice, "a.txt", b"secret", project=pid)).json()
    for method, path in (
        ("GET", f"{D}/{doc['id']}"),
        ("GET", f"{D}/{doc['id']}/content"),
        ("DELETE", f"{D}/{doc['id']}"),
        ("GET", f"{P}/{pid}/documents"),
        ("DELETE", f"{P}/{pid}/files/{doc['id']}"),
    ):
        resp = await client.request(method, path, headers=bob)
        assert resp.status_code == 404, (method, path)
    assert (await client.get(D, headers=bob)).json()["total"] == 0
    # uploading into someone else's project is 404 and stores nothing
    before = len(stored_files(upload_root))
    resp = await upload(client, bob, "b.txt", b"x", project=pid)
    assert resp.status_code == 404
    assert len(stored_files(upload_root)) == before
    assert (await client.get(f"{D}/{doc['id']}", headers=alice)).status_code == 200


async def test_endpoints_require_authentication(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]]
) -> None:
    pid, h = project_id
    doc = (await upload(client, h, "a.txt", b"x", project=pid)).json()
    for method, path in (
        ("POST", D),
        ("GET", D),
        ("GET", f"{D}/{doc['id']}"),
        ("GET", f"{D}/{doc['id']}/content"),
        ("DELETE", f"{D}/{doc['id']}"),
        ("POST", f"{P}/{pid}/documents"),
        ("GET", f"{P}/{pid}/documents"),
        ("DELETE", f"{P}/{pid}/files/{doc['id']}"),
    ):
        assert (await client.request(method, path)).status_code == 401, (method, path)


async def test_docx_upload_is_typed_and_stored(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]]
) -> None:
    pid, h = project_id
    resp = await upload(client, h, "Guide.DOCX", DOCX, project=pid)
    assert resp.status_code == 201 and resp.json()["file_type"] == "docx"


async def test_a_signed_in_upload_over_the_body_cap_is_413_and_stores_nothing(
    client: httpx.AsyncClient, project_id: tuple[str, dict[str, str]], upload_root: Path
) -> None:
    # covers: F-DOC-01
    pid, h = project_id
    sent = 0

    async def body() -> AsyncIterator[bytes]:  # chunked: there is no Content-Length
        nonlocal sent
        yield b'--b\r\nContent-Disposition: form-data; name="file"; filename="big.bin"\r\n\r\n'
        for _ in range(64):  # 16 MB against a cap of 2 MB
            sent += 1
            yield b"x" * (256 * 1024)
        yield b"\r\n--b--\r\n"

    resp = await client.post(
        f"{P}/{pid}/documents",
        content=body(),
        headers={**h, "Content-Type": "multipart/form-data; boundary=b"},
    )
    assert resp.status_code == 413
    assert resp.json()["error"]["details"]["reason"] == "request_too_large"
    assert sent < 10
    assert stored_files(upload_root) == []
