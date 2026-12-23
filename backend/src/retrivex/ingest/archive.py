"""ZIP archive planning and streaming extraction (F-DOC-04).

Pure logic: no FastAPI or database imports. Nothing from the archive is ever used as a storage
path (members are stored under random names by `storage.store_stream`), so a zip-slip name can
only be reported, never followed. Uncompressed bytes are counted as they are read, so a lying
header cannot exceed the limit. That holds only for stored and deflated members: `zipfile`
decompresses bzip2 and LZMA input without an output limit, so those are never opened. The central
directory is measured before `zipfile` parses it. Every failed member is reported with a reason,
and every skipped one is reported or counted.
"""

import lzma
import posixpath
import struct
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

import anyio

CHUNK_BYTES = 64 * 1024

# The only methods `zipfile` reads with a bound on each decompressed piece.
READABLE_COMPRESSION = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})

# Skipped entries named in one request's answer; the rest are only counted.
MAX_LISTED_SKIPPED = 1000
# An upload may hold this many times `zip_max_entries` entries, of any kind, before it is refused.
ENTRIES_PER_ACCEPTED = 10
# Central directory size allowed per archive: this much per permitted entry, never under the floor.
DIRECTORY_BYTES_PER_ENTRY = 512
MIN_DIRECTORY_BYTES = 1024 * 1024
_RECORD = struct.Struct(zipfile.structCentralDir)  # type: ignore[attr-defined]
_RECORD_SIGNATURE: bytes = zipfile.stringCentralDir  # type: ignore[attr-defined]
_ZIP64_TRAILER_BYTES = 76  # ZIP64 end record and locator

# Spec F-DOC-04: members whose path holds one of these segments, or whose base name matches.
SKIPPED_SEGMENTS = frozenset({"__MACOSX", ".git", "node_modules", "__pycache__"})
SKIPPED_NAMES = frozenset({".DS_Store", "Thumbs.db"})

REASON_MACOS = "macos_metadata"
REASON_JUNK = "ignored_name"
REASON_DOTFILE = "hidden_file"
REASON_UNSAFE = "unsafe_path"
REASON_NESTED_ZIP = "nested_zip"
REASON_ENTRY_LIMIT = "entry_limit"
REASON_ENCRYPTED = "encrypted"
REASON_CORRUPT = "corrupt_entry"
REASON_TOO_LARGE = "zip_too_large"
REASON_UNSUPPORTED = "unsupported_compression"
REASON_TOO_MANY = "too_many_entries"
REASON_NOT_LISTED = "more_skipped"
REASON_INVALID = "invalid_zip"

# Everything a damaged or unsupported member can raise while it is opened or read.
CORRUPT_ENTRY_ERRORS = (
    zipfile.BadZipFile,
    zlib.error,
    lzma.LZMAError,
    EOFError,
    RuntimeError,  # includes NotImplementedError (unknown compression)
    OSError,  # includes a damaged bzip2 stream
)
# Opening also parses the local header, whose name may be flagged UTF-8 and not be.
OPEN_ENTRY_ERRORS = (*CORRUPT_ENTRY_ERRORS, ValueError, OverflowError)
# What a damaged or unsupported central directory can raise.
OPEN_ARCHIVE_ERRORS = (
    zipfile.BadZipFile,
    OSError,
    ValueError,  # includes a name that is not the UTF-8 it claims to be
    OverflowError,
    NotImplementedError,  # a ZIP version from the future
    struct.error,
)


class ArchiveRejected(Exception):
    """The whole archive is refused (unreadable, or over the total size limit)."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


@dataclass(frozen=True)
class SkippedEntry:
    path: str
    reason: str
    message: str


@dataclass(frozen=True)
class Member:
    """A member that will be extracted. `name` is the base name used as the display name."""

    info: zipfile.ZipInfo
    path: str
    name: str


@dataclass
class ArchivePlan:
    members: list[Member] = field(default_factory=list)
    skipped: list[SkippedEntry] = field(default_factory=list)
    omitted: int = 0  # skipped entries past the listing limit
    declared_bytes: int = 0

    @property
    def omitted_message(self) -> str:
        return f"{self.omitted} more skipped entries are not listed"


class EntryBudget:
    """Entries, of any kind, that the archives of one request may hold in total."""

    def __init__(self, max_entries: int) -> None:
        self.limit = max_entries * ENTRIES_PER_ACCEPTED
        self.used = 0

    def too_many(self) -> ArchiveRejected:
        return ArchiveRejected(
            REASON_TOO_MANY, f"More than {self.limit} ZIP entries in one request"
        )


def _records_from(stream: IO[bytes], start: int, size: int, stop_after: int) -> int:
    """Central directory records `zipfile` would find at `start`, counted up to `stop_after` + 1."""
    stream.seek(start)
    data = stream.read(size)
    count = position = 0
    while count <= stop_after and position + _RECORD.size <= len(data):
        record = _RECORD.unpack_from(data, position)
        if record[0] != _RECORD_SIGNATURE:
            break
        count += 1
        position += _RECORD.size + sum(record[12:15])  # name, extra field, comment
    return count


def _count_entries(path: Path, budget: EntryBudget) -> int:
    """Entries `zipfile.ZipFile(path)` would create, without creating them.

    The count in the end record is ignored, as `zipfile` ignores it: the directory's size says
    how far it reads.
    """
    with path.open("rb") as stream:
        # The reader `ZipFile` itself uses, so both see the same record, ZIP64 included.
        end = zipfile._EndRecData(stream)  # type: ignore[attr-defined]
        if not end:
            return 0  # `ZipFile` refuses it
        size, location = int(end[5]), int(end[9])
        max_size = max(MIN_DIRECTORY_BYTES, budget.limit * DIRECTORY_BYTES_PER_ENTRY)
        if size > max_size:
            raise ArchiveRejected(
                REASON_TOO_MANY,
                f"The ZIP's list of entries is larger than {max_size / (1024 * 1024):.1f} MB",
            )
        # Python patch releases differ on whether `location` still includes the ZIP64 records:
        # count at both places the directory can start and take the larger.
        starts = (location - size, location - size - _ZIP64_TRAILER_BYTES)
        return max(
            (_records_from(stream, s, size, budget.limit) for s in starts if s >= 0), default=0
        )


def open_archive(path: Path, budget: EntryBudget) -> zipfile.ZipFile:
    """`ZipFile(path)`, refused before it is parsed when it holds more entries than `budget`
    still allows. Raises `ArchiveRejected`; blocking."""
    try:
        count = _count_entries(path, budget)
        if budget.used + count > budget.limit:
            raise budget.too_many()
        archive = zipfile.ZipFile(path)
    except OPEN_ARCHIVE_ERRORS as exc:
        raise ArchiveRejected(REASON_INVALID, "File is not a readable ZIP archive") from exc
    budget.used += count
    return archive


def _classify(path: str) -> tuple[str, str] | None:
    """(reason, message) when the member must be skipped, else None."""
    normalised = path.replace("\\", "/")
    segments = [s for s in normalised.split("/") if s]
    if normalised.startswith("/") or ".." in segments or (len(path) > 1 and path[1] == ":"):
        return REASON_UNSAFE, "Path would leave the extraction directory"
    if "__MACOSX" in segments:
        return REASON_MACOS, "macOS metadata folder"
    if any(s in SKIPPED_SEGMENTS for s in segments):
        return REASON_JUNK, "Ignored folder (.git, node_modules, __pycache__)"
    base = segments[-1] if segments else ""
    if base in SKIPPED_NAMES or base.endswith(".pyc"):
        return REASON_JUNK, "Ignored file name"
    if base.startswith("."):
        return REASON_DOTFILE, "Hidden file (name starts with a dot)"
    if base.lower().endswith(".zip"):
        return REASON_NESTED_ZIP, "Nested ZIP archives are not expanded"
    return None


def plan_archive(
    archive: zipfile.ZipFile,
    *,
    max_entries: int,
    max_total_bytes: int,
    max_listed: int = MAX_LISTED_SKIPPED,
) -> ArchivePlan:
    """Decide which members are extracted.

    Directory entries are structure, not content, and are not reported. Of the remaining
    candidates the first `max_entries` are accepted; the rest are skipped, as are members that
    are neither stored nor deflated. The first `max_listed` skipped members are reported and the
    others counted in `omitted`. If the declared uncompressed sizes of the accepted members exceed
    `max_total_bytes` the archive is rejected (the real byte count is enforced again while
    extracting).
    """
    plan = ArchivePlan()

    def skip(path: str, reason: str, message: str) -> None:
        if len(plan.skipped) < max_listed:
            plan.skipped.append(SkippedEntry(path, reason, message))
        else:
            plan.omitted += 1

    for info in archive.infolist():
        if info.is_dir():
            continue
        path = info.filename
        verdict = _classify(path)
        if verdict is not None:
            skip(path, *verdict)
            continue
        if len(plan.members) >= max_entries:
            skip(path, REASON_ENTRY_LIMIT, f"More than {max_entries} entries")
            continue
        if info.flag_bits & 0x1:
            skip(path, REASON_ENCRYPTED, "Entry is encrypted")
            continue
        if info.compress_type not in READABLE_COMPRESSION:
            method = zipfile.compressor_names.get(  # type: ignore[attr-defined]
                info.compress_type, str(info.compress_type)
            )
            skip(
                path,
                REASON_UNSUPPORTED,
                f"Compression method {method} is not supported: only stored and deflated "
                "entries are read",
            )
            continue
        name = posixpath.basename(path.replace("\\", "/"))
        plan.members.append(Member(info=info, path=path, name=name))
        plan.declared_bytes += info.file_size
    if plan.declared_bytes > max_total_bytes:
        raise ArchiveRejected(
            REASON_TOO_LARGE,
            f"Archive declares more than {max_total_bytes / (1024 * 1024):g} MB uncompressed",
        )
    return plan


class ByteBudget:
    """Total uncompressed bytes an archive may produce; counts what is really read."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0

    def check(self, size: int) -> None:
        """Raise if `size` more bytes would not fit."""
        if self.used + size > self.limit:
            raise ArchiveRejected(
                REASON_TOO_LARGE,
                f"Archive expands to more than {self.limit / (1024 * 1024):g} MB",
            )

    def consume(self, size: int) -> None:
        self.check(size)
        self.used += size


class MemberReader:
    """Async chunk reader over one zip member that charges every byte to a `ByteBudget`.

    Satisfies the `ChunkReader` protocol of `storage.store_stream`. Reads run in a thread.
    """

    def __init__(self, stream: IO[bytes], budget: ByteBudget) -> None:
        self._stream = stream
        self._budget = budget

    async def read(self, size: int = -1, /) -> bytes:
        want = CHUNK_BYTES if size < 0 else min(size, CHUNK_BYTES)
        chunk: bytes = await anyio.to_thread.run_sync(self._stream.read, want)
        self._budget.consume(len(chunk))
        return chunk


def open_member(archive: zipfile.ZipFile, member: Member) -> IO[bytes]:
    """Open one member for reading (raises one of `OPEN_ENTRY_ERRORS`)."""
    return archive.open(member.info)
