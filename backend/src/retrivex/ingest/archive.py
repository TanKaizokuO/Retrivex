"""ZIP archive planning and streaming extraction (F-DOC-04).

Pure logic: no FastAPI or database imports. Nothing from the archive is ever used as a storage
path (members are stored under random names by `storage.store_stream`), so a zip-slip name can
only be reported, never followed. Uncompressed bytes are counted as they are read, so a lying
header cannot exceed the limit. Every skipped or failed member is reported with a reason.
"""

import lzma
import posixpath
import zipfile
import zlib
from dataclasses import dataclass, field
from typing import IO

import anyio

CHUNK_BYTES = 64 * 1024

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

# Everything a damaged or unsupported member can raise while it is opened or read.
CORRUPT_ENTRY_ERRORS = (
    zipfile.BadZipFile,
    zlib.error,
    lzma.LZMAError,
    EOFError,
    RuntimeError,  # includes NotImplementedError (unknown compression)
    OSError,  # includes a damaged bzip2 stream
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
    declared_bytes: int = 0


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
    archive: zipfile.ZipFile, *, max_entries: int, max_total_bytes: int
) -> ArchivePlan:
    """Decide which members are extracted.

    Directory entries are structure, not content, and are not reported. Of the remaining
    candidates the first `max_entries` are accepted; the rest are reported as skipped. If the
    declared uncompressed sizes of the accepted members exceed `max_total_bytes` the archive is
    rejected (the real byte count is enforced again while extracting).
    """
    plan = ArchivePlan()
    for info in archive.infolist():
        if info.is_dir():
            continue
        path = info.filename
        verdict = _classify(path)
        if verdict is not None:
            plan.skipped.append(SkippedEntry(path, verdict[0], verdict[1]))
            continue
        if len(plan.members) >= max_entries:
            plan.skipped.append(
                SkippedEntry(path, REASON_ENTRY_LIMIT, f"More than {max_entries} entries")
            )
            continue
        if info.flag_bits & 0x1:
            plan.skipped.append(SkippedEntry(path, REASON_ENCRYPTED, "Entry is encrypted"))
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
    """Open one member for reading (raises one of `CORRUPT_ENTRY_ERRORS`)."""
    return archive.open(member.info)
