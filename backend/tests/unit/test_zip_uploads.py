"""Hostile ZIP uploads: what the API process reads, parses and returns (review B2).

covers: F-DOC-04, F-ANL-05
"""

import io
import struct
import types
import uuid
import zipfile
from pathlib import Path
from typing import Any

import pytest

from hostile import (
    bad_utf8_name_zip,
    empty_entries_zip,
    lying_zip,
    unsupported_version_zip,
)
from retrivex.analysis import report, service
from retrivex.config import Settings
from retrivex.ingest.archive import ArchiveRejected

MB = 1024 * 1024


class Upload:
    def __init__(self, data: bytes) -> None:
        self._data = io.BytesIO(data)

    async def read(self, size: int = -1, /) -> bytes:
        return self._data.read(size)


async def expand(
    tmp_path: Path, data: bytes, budget: service.RequestBudget | None = None, **overrides: Any
) -> list[report.Source]:
    """What `/analyze/corpus` makes of one uploaded ZIP."""
    settings = Settings(upload_dir=str(tmp_path), **overrides)
    return await service.sources_from_upload(
        settings,
        types.SimpleNamespace(id=uuid.uuid4()),  # type: ignore[arg-type]
        "x.zip",
        Upload(data),
        budget or service.RequestBudget.from_settings(settings),
    )


def files_under(path: Path) -> list[Path]:
    return [p for p in path.rglob("*") if p.is_file()]


@pytest.fixture
def decompressors(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, list[int]]]:
    """(compression type, size of each output) of every decompressor `zipfile` makes here."""
    made: list[tuple[int, list[int]]] = []
    real = zipfile._get_decompressor  # type: ignore[attr-defined]

    class Spy:
        def __init__(self, inner: Any, sizes: list[int]) -> None:
            self.inner, self.sizes = inner, sizes

        def decompress(self, *args: Any) -> bytes:
            out: bytes = self.inner.decompress(*args)
            self.sizes.append(len(out))
            return out

        def __getattr__(self, name: str) -> Any:
            return getattr(self.inner, name)

    def spy(compression: int) -> Any:
        inner = real(compression)
        if inner is None:
            return None
        sizes: list[int] = []
        made.append((compression, sizes))
        return Spy(inner, sizes)

    monkeypatch.setattr(zipfile, "_get_decompressor", spy)
    return made


@pytest.fixture
def parsed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """One item each time `zipfile` parses a whole central directory."""
    calls: list[str] = []
    real = zipfile.ZipFile._RealGetContents  # type: ignore[attr-defined]

    def spy(self: zipfile.ZipFile) -> None:
        calls.append("parsed")
        real(self)

    monkeypatch.setattr(zipfile.ZipFile, "_RealGetContents", spy)
    return calls


# -- only stored and deflated entries are read ------------------------------------------------


@pytest.mark.parametrize("compression", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
async def test_an_entry_that_cannot_be_read_in_bounded_memory_is_never_opened(
    tmp_path: Path, decompressors: list[tuple[int, list[int]]], compression: int
) -> None:
    data = lying_zip(compression)
    decompressors.clear()
    sources = await expand(tmp_path, data, zip_max_total_mb=1)
    assert decompressors == []
    assert [(s.name, s.text) for s in sources] == [("x.zip/a.txt", "")]
    assert "only stored and deflated" in str(sources[0].error)


async def test_a_deflated_entry_with_a_lying_size_is_read_in_bounded_pieces(
    tmp_path: Path, decompressors: list[tuple[int, list[int]]]
) -> None:
    data = lying_zip(zipfile.ZIP_DEFLATED, real_mb=50)
    decompressors.clear()
    sources = await expand(tmp_path, data, zip_max_total_mb=1)
    assert [s.text for s in sources] == ["hello text"]  # cut to the declared size
    sizes = [size for _, outputs in decompressors for size in outputs]
    assert sizes and max(sizes) <= 64 * 1024 and sum(sizes) <= 64 * 1024


# -- entry count ------------------------------------------------------------------------------


def lie_about_the_count(data: bytes) -> bytes:
    patched = bytearray(data)
    struct.pack_into("<HH", patched, patched.rfind(b"PK\x05\x06") + 8, 1, 1)
    return bytes(patched)


def zip64(monkeypatch: pytest.MonkeyPatch, count: int) -> bytes:
    """`count` entries, with the totals in the ZIP64 record as for a huge archive."""
    with monkeypatch.context() as patch:
        patch.setattr(zipfile, "ZIP_FILECOUNT_LIMIT", 1)
        data = empty_entries_zip(count, ".")
    assert b"PK\x06\x06" in data
    return data


def long_directory() -> bytes:
    """Few entries, but a central directory of megabytes."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for i in range(40):
            info = zipfile.ZipInfo(f".{i}")
            info.comment = b"c" * 60_000
            zf.writestr(info, b"")
    return buffer.getvalue()


@pytest.mark.parametrize("shape", ["plain", "lying count", "zip64", "prepended", "long"])
async def test_an_archive_with_too_many_entries_is_refused_before_it_is_parsed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parsed: list[str], shape: str
) -> None:
    if shape == "zip64":
        data = zip64(monkeypatch, 101)
    elif shape == "long":
        data = long_directory()
    else:
        data = empty_entries_zip(101, ".")
        if shape == "lying count":
            data = lie_about_the_count(data)
        if shape == "prepended":
            data = b"PK\x03\x04" + b"\0" * 500 + data
    parsed.clear()
    with pytest.raises(ArchiveRejected) as info:
        await expand(tmp_path, data, zip_max_entries=10)  # at most 10 x 10 are listed
    assert info.value.reason == "too_many_entries"
    assert parsed == []


@pytest.mark.parametrize("zip64_records", [False, True], ids=["plain", "zip64"])
async def test_an_archive_at_the_entry_limit_is_still_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, zip64_records: bool
) -> None:
    data = zip64(monkeypatch, 100) if zip64_records else empty_entries_zip(100, ".")
    sources = await expand(tmp_path, b"PK\x03\x04" + b"\0" * 500 + data, zip_max_entries=10)
    assert len(sources) == 100


async def test_the_entry_limit_covers_every_archive_of_a_request(tmp_path: Path) -> None:
    data = empty_entries_zip(60, ".")
    budget = service.RequestBudget.from_settings(Settings(zip_max_entries=10))
    assert len(await expand(tmp_path, data, budget, zip_max_entries=10)) == 60
    with pytest.raises(ArchiveRejected) as info:
        await expand(tmp_path, data, budget, zip_max_entries=10)
    assert info.value.reason == "too_many_entries"


async def test_the_skipped_entries_returned_are_capped_with_a_count(tmp_path: Path) -> None:
    budget = service.RequestBudget.from_settings(Settings())
    first = await expand(tmp_path, empty_entries_zip(1500, "."), budget)
    assert len(first) == 1001
    assert first[-1].name == "x.zip"
    assert "500 more skipped entries" in str(first[-1].error)
    second = await expand(tmp_path, empty_entries_zip(3, "."), budget)  # same request
    assert [(s.name, "3 more" in str(s.error)) for s in second] == [("x.zip", True)]


# -- damaged headers --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "data",
    [unsupported_version_zip(), bad_utf8_name_zip(local_only=False)],
    ids=["version-9.9", "central-name"],
)
async def test_an_unreadable_central_directory_rejects_the_archive(
    tmp_path: Path, data: bytes
) -> None:
    with pytest.raises(ArchiveRejected) as info:
        await expand(tmp_path, data)
    assert info.value.reason == "invalid_zip"


async def test_a_bad_name_in_a_local_header_fails_that_entry_alone(tmp_path: Path) -> None:
    sources = await expand(tmp_path, bad_utf8_name_zip(local_only=True))
    assert [(s.name, s.error) for s in sources] == [
        ("x.zip/good.txt", None),
        ("x.zip/bq.txt", "Entry is corrupt or cannot be read"),
    ]
    assert files_under(tmp_path) == []
