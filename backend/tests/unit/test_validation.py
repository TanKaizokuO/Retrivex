"""Upload validation and storage. covers: F-DOC-01, F-DOC-02"""

import re
import uuid
from pathlib import Path

import pytest

from retrivex.ingest import storage
from retrivex.ingest.validation import (
    DOCUMENT_TYPES,
    EXTENSION_TYPES,
    LEGACY_DOC_MESSAGE,
    UPLOAD_CHUNK_BYTES,
    UploadRejected,
    UploadValidator,
    check_not_legacy_doc,
    detect_file_type,
    sanitize_filename,
    storage_extension,
)

MB = 1024 * 1024


def run(file_type: str, body: bytes, *, max_bytes: int = MB, piece: int = 7) -> UploadValidator:
    validator = UploadValidator(file_type, max_bytes)
    for i in range(0, len(body), piece):
        validator.feed(body[i : i + piece])
    validator.finish()
    return validator


def rejected(file_type: str, body: bytes, **kw: int) -> UploadRejected:
    with pytest.raises(UploadRejected) as info:
        run(file_type, body, **kw)
    return info.value


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("report.PDF", "pdf"),
        ("a.txt", "txt"),
        ("a.rst", "txt"),
        ("a.RTF", "txt"),
        ("a.log", "txt"),
        ("a.md", "md"),
        ("a.markdown", "md"),
        ("a.docx", "docx"),
        ("a.doc", "doc"),
        ("a.htm", "html"),
        ("a.csv", "csv"),
        ("a.json", "json"),
        ("a.xml", "xml"),
        ("a.yml", "yaml"),
        ("a.py", "code"),
        ("a.less", "code"),
        ("a.toml", "config"),
        (".env", "config"),
        ("a.ZIP", "zip"),
        ("data.bin", "unknown"),
        ("Makefile", "unknown"),
        ("trailing.", "unknown"),
        ("archive.tar.gz", "unknown"),
    ],
)
def test_type_detection_follows_the_extension_map(name: str, expected: str) -> None:
    # covers: F-DOC-01
    assert detect_file_type(name) == expected
    assert expected in DOCUMENT_TYPES


def test_extension_map_matches_appendix_b1() -> None:
    # covers: F-DOC-01
    assert len(DOCUMENT_TYPES) == 14
    assert set(EXTENSION_TYPES.values()) <= set(DOCUMENT_TYPES)
    assert len(EXTENSION_TYPES) == 48  # 1+5+2+1+1+2+1+1+1+2+25+5+1 listed extensions


def test_filename_sanitising() -> None:
    # covers: F-DOC-02
    assert sanitize_filename("../x.txt") == "x.txt"
    assert sanitize_filename("C:\\dir\\report.pdf") == "report.pdf"
    assert sanitize_filename("a\x00b\n.txt") == "ab.txt"
    assert sanitize_filename("..") is None
    assert sanitize_filename("   ") is None
    assert sanitize_filename("") is None
    assert sanitize_filename(None) is None
    long = sanitize_filename("x" * 400 + ".pdf")
    assert long is not None and len(long) == 255 and long.endswith(".pdf")


def test_stored_name_is_random_hex_with_safe_extension() -> None:
    # covers: F-DOC-02
    for original, suffix in (("x.txt", ".txt"), ("X.PDF", ".pdf"), ("noext", ""), ("a.t$x", ".tx")):
        name = storage.stored_name_for(original)
        assert re.fullmatch(r"[0-9a-f]{32}" + re.escape(suffix), name), name
    assert storage.stored_name_for("a.txt") != storage.stored_name_for("a.txt")
    assert storage_extension("a." + "z" * 40) == "." + "z" * 16


def test_pdf_signature() -> None:
    # covers: F-DOC-01
    run("pdf", b"%PDF-1.7\n...rest")
    err = rejected("pdf", b"this is not a pdf at all")
    assert err.status_code == 400 and err.reason == "invalid_content"
    assert rejected("pdf", b"%PD").status_code == 400  # shorter than the signature
    # a single-byte stream still sees the whole signature
    run("pdf", b"%PDF", piece=1)


def test_zip_and_docx_need_the_pk_signature() -> None:
    # covers: F-DOC-01
    run("zip", b"PK\x03\x04data")
    run("docx", b"PK\x03\x04data")
    assert rejected("zip", b"not a zip").status_code == 400
    assert rejected("docx", b"%PDF-1.4").status_code == 400


def test_text_types_must_be_utf8_without_nul() -> None:
    # covers: F-DOC-01
    for kind in ("txt", "md", "html", "csv", "json", "xml", "yaml", "code", "config"):
        run(kind, "héllo wörld \u2713".encode())
    run("txt", b"\xef\xbb\xbfwith bom")
    assert rejected("txt", b"abc\x00def").reason == "invalid_content"
    assert rejected("txt", b"\xff\xfe invalid").reason == "invalid_content"
    assert rejected("txt", "caf\u00e9".encode("latin-1")).status_code == 400
    # a multibyte sequence cut at the end of the file is invalid; across pieces it is fine
    assert rejected("md", "é".encode()[:1]).status_code == 400
    run("md", "é".encode(), piece=1)
    # unknown types are not content-checked
    run("unknown", b"\x00\x01\xff binary")


def test_text_check_only_covers_the_first_window() -> None:
    # covers: F-DOC-01
    body = b"a" * UPLOAD_CHUNK_BYTES + b"\x00\xff"
    run("txt", body, max_bytes=2 * MB, piece=10_000)


def test_size_limit_is_enforced_while_streaming() -> None:
    # covers: F-DOC-01
    validator = UploadValidator("unknown", 100)
    validator.feed(b"x" * 100)  # exactly at the limit is fine
    with pytest.raises(UploadRejected) as info:
        validator.feed(b"y")
    assert info.value.status_code == 413 and info.value.reason == "file_too_large"
    assert rejected("txt", b"x" * 20, max_bytes=10).status_code == 413


def test_empty_file_is_rejected() -> None:
    err = rejected("txt", b"")
    assert err.status_code == 400 and err.reason == "empty_file"


def test_legacy_doc_is_415_with_the_documented_message() -> None:
    # covers: F-DOC-01
    with pytest.raises(UploadRejected) as info:
        check_not_legacy_doc(detect_file_type("old.DOC"))
    assert info.value.status_code == 415
    assert info.value.message == LEGACY_DOC_MESSAGE == "Legacy .doc is not supported; save as .docx"
    check_not_legacy_doc("docx")


class _Reader:
    def __init__(self, body: bytes) -> None:
        self._body = body
        self.reads: list[int] = []

    async def read(self, size: int = -1, /) -> bytes:
        self.reads.append(size)
        out, self._body = self._body[:size], self._body[size:]
        return out


async def test_store_stream_writes_private_file_and_hashes(tmp_path: Path) -> None:
    # covers: F-DOC-02
    owner, project = uuid.uuid4(), uuid.uuid4()
    body = b"hello retrivex " * 10_000  # spans several 64 KiB pieces
    reader = _Reader(body)
    root = tmp_path / "does" / "not" / "exist"  # created on demand
    stored = await storage.store_stream(
        root,
        owner_id=owner,
        project_id=project,
        original_filename="../x.txt",
        reader=reader,
        validator=UploadValidator("txt", MB),
    )
    assert set(reader.reads) == {UPLOAD_CHUNK_BYTES}
    assert re.fullmatch(r"[0-9a-f]{32}\.txt", stored.stored_name)
    assert stored.key == f"{owner}/{project}/{stored.stored_name}"
    path = storage.resolve(root, stored.key)
    assert path.read_bytes() == body and stored.size == len(body)
    import hashlib

    assert stored.sha256 == hashlib.sha256(body).hexdigest()
    assert storage.delete_file(root, stored.key) is True
    assert not path.exists()
    assert storage.delete_file(root, stored.key) is True  # already gone is fine


async def test_store_stream_removes_partial_file_on_rejection(tmp_path: Path) -> None:
    # covers: F-DOC-01, F-DOC-02
    owner = uuid.uuid4()
    with pytest.raises(UploadRejected) as info:
        await storage.store_stream(
            tmp_path,
            owner_id=owner,
            project_id=None,
            original_filename="big.bin",
            reader=_Reader(b"x" * (3 * UPLOAD_CHUNK_BYTES)),
            validator=UploadValidator("unknown", UPLOAD_CHUNK_BYTES + 1),
        )
    assert info.value.status_code == 413
    leftovers = [p for p in (tmp_path / str(owner)).rglob("*") if p.is_file()]
    assert leftovers == []


def test_resolve_refuses_paths_outside_the_root(tmp_path: Path) -> None:
    # covers: F-DOC-02
    with pytest.raises(ValueError):
        storage.resolve(tmp_path, "../escape.txt")
    assert storage.delete_file(tmp_path, "../escape.txt") is False
