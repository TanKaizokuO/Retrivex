"""ZIP planning and byte accounting.

covers: F-DOC-04
"""

import io
import zipfile

import pytest

from retrivex.ingest import archive
from retrivex.ingest.archive import (
    ArchiveRejected,
    ByteBudget,
    MemberReader,
    plan_archive,
)

MB = 1024 * 1024


def make_zip(entries: dict[str, bytes]) -> zipfile.ZipFile:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return zipfile.ZipFile(io.BytesIO(buffer.getvalue()))


def test_skip_rules_report_every_entry_with_a_reason() -> None:
    zf = make_zip(
        {
            "docs/a.txt": b"a",
            "docs/sub/": b"",
            "__MACOSX/docs/._a.txt": b"x",
            ".DS_Store": b"x",
            "docs/Thumbs.db": b"x",
            ".git/config": b"x",
            "node_modules/pkg/index.js": b"x",
            "src/__pycache__/m.cpython-312.pyc": b"x",
            "src/mod.pyc": b"x",
            "docs/.hidden": b"x",
            "inner.zip": b"PK",
            "b.md": b"b",
        }
    )
    plan = plan_archive(zf, max_entries=100, max_total_bytes=MB)
    assert [m.path for m in plan.members] == ["docs/a.txt", "b.md"]
    assert [m.name for m in plan.members] == ["a.txt", "b.md"]
    reasons = {s.path: s.reason for s in plan.skipped}
    assert reasons == {
        "__MACOSX/docs/._a.txt": archive.REASON_MACOS,
        ".DS_Store": archive.REASON_JUNK,
        "docs/Thumbs.db": archive.REASON_JUNK,
        ".git/config": archive.REASON_JUNK,
        "node_modules/pkg/index.js": archive.REASON_JUNK,
        "src/__pycache__/m.cpython-312.pyc": archive.REASON_JUNK,
        "src/mod.pyc": archive.REASON_JUNK,
        "docs/.hidden": archive.REASON_DOTFILE,
        "inner.zip": archive.REASON_NESTED_ZIP,
    }
    assert all(s.message for s in plan.skipped)


def test_zip_slip_paths_are_reported_not_followed() -> None:
    zf = make_zip({"../evil.txt": b"x", "a/../../b.txt": b"x", "/abs.txt": b"x", "ok.txt": b"x"})
    plan = plan_archive(zf, max_entries=10, max_total_bytes=MB)
    assert [m.path for m in plan.members] == ["ok.txt"]
    assert {s.reason for s in plan.skipped} == {archive.REASON_UNSAFE}
    assert len(plan.skipped) == 3


def test_entry_limit_accepts_the_first_1000_and_reports_200_skipped() -> None:
    zf = make_zip({f"f{i:04d}.txt": b"x" for i in range(1200)})
    plan = plan_archive(zf, max_entries=1000, max_total_bytes=MB)
    assert len(plan.members) == 1000
    assert len(plan.skipped) == 200
    assert {s.reason for s in plan.skipped} == {archive.REASON_ENTRY_LIMIT}
    assert plan.skipped[0].path == "f1000.txt"


def test_declared_total_over_the_limit_rejects_the_archive() -> None:
    zf = make_zip({"a.txt": b"\0" * (600 * 1024), "b.txt": b"\0" * (600 * 1024)})
    with pytest.raises(ArchiveRejected) as exc:
        plan_archive(zf, max_entries=10, max_total_bytes=MB)
    assert exc.value.reason == archive.REASON_TOO_LARGE


def test_encrypted_member_is_skipped_with_a_reason() -> None:
    zf = make_zip({"a.txt": b"x", "b.txt": b"y"})
    zf.infolist()[0].flag_bits |= 0x1
    plan = plan_archive(zf, max_entries=10, max_total_bytes=MB)
    assert [m.path for m in plan.members] == ["b.txt"]
    assert plan.skipped[0].reason == archive.REASON_ENCRYPTED


def test_byte_budget_counts_real_bytes() -> None:
    budget = ByteBudget(100)
    budget.consume(60)
    budget.consume(40)
    with pytest.raises(ArchiveRejected):
        budget.consume(1)


async def test_zip_bomb_declared_small_but_actually_large_stops_at_the_limit() -> None:
    """The member header (planning) says 10 bytes; the stream really holds 5 MB."""
    zf = make_zip({"bomb.txt": b"0123456789"})
    plan = plan_archive(zf, max_entries=10, max_total_bytes=1 * MB)
    assert plan.declared_bytes == 10  # passes the declared-size check
    budget = ByteBudget(1 * MB)
    reader = MemberReader(io.BytesIO(b"\0" * (5 * MB)), budget)
    read = 0
    with pytest.raises(ArchiveRejected):
        while chunk := await reader.read(64 * 1024):
            read += len(chunk)
    assert read <= 1 * MB  # stopped as soon as the budget was exceeded
    assert budget.used <= 1 * MB + 64 * 1024


async def test_member_reader_reads_everything_within_the_budget() -> None:
    budget = ByteBudget(1 * MB)
    reader = MemberReader(io.BytesIO(b"abc" * 100_000), budget)
    data = b""
    while chunk := await reader.read(-1):
        data += chunk
    assert len(data) == 300_000
    assert budget.used == 300_000
