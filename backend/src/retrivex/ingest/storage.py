"""Original file storage (F-DOC-02): private random names, streamed writes, deletion.

A stored document is addressed by a key relative to the upload root:
`<owner_id>/<project_id or "standalone">/<32 hex><.ext>`. No part of the key comes from user
input except a sanitised extension, and `resolve` refuses anything that leaves the root.
"""

import hashlib
import logging
import secrets
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import anyio

from retrivex.ingest.validation import (
    UPLOAD_CHUNK_BYTES,
    UploadValidator,
    storage_extension,
)

logger = logging.getLogger(__name__)

STANDALONE_DIR = "standalone"


class ChunkReader(Protocol):
    async def read(self, size: int = -1, /) -> bytes: ...


@dataclass(frozen=True)
class StoredFile:
    key: str  # relative to the upload root; this is what `documents.file_path` holds
    stored_name: str
    size: int
    sha256: str


def stored_name_for(original_filename: str) -> str:
    """32 random hex characters plus the sanitised, lower-cased original extension."""
    return secrets.token_hex(16) + storage_extension(original_filename)


def _scope_dir(owner_id: uuid.UUID, project_id: uuid.UUID | None) -> str:
    return f"{owner_id}/{project_id if project_id is not None else STANDALONE_DIR}"


def resolve(upload_root: str | Path, key: str) -> Path:
    """Absolute path of `key`; raises ValueError if it would leave the upload root."""
    root = Path(upload_root).resolve()
    path = (root / key).resolve()
    if not path.is_relative_to(root):
        raise ValueError("stored path escapes the upload directory")
    return path


class NotKept(Exception):
    """A file that is valid but larger than the `keep_bytes` asked for: it was not written."""

    def __init__(self, size: int) -> None:
        super().__init__(f"{size} bytes")
        self.size = size


async def store_stream(
    upload_root: str | Path,
    *,
    owner_id: uuid.UUID,
    project_id: uuid.UUID | None,
    original_filename: str,
    reader: ChunkReader,
    validator: UploadValidator,
    keep_bytes: int | None = None,
) -> StoredFile:
    """Stream `reader` to a new private file in 64 KiB pieces, validating as it goes.

    A file larger than `keep_bytes` is still read and validated to its end, but not written, and
    raises `NotKept`; a negative `keep_bytes` writes nothing at all. On any failure (rejection, I/O
    error, cancellation) the partial file is removed.
    """
    name = stored_name_for(original_filename)
    key = f"{_scope_dir(owner_id, project_id)}/{name}"
    path = resolve(upload_root, key)
    digest = hashlib.sha256()
    keep = keep_bytes is None or keep_bytes >= 0
    out = None
    completed = False
    try:
        if keep:
            path.parent.mkdir(parents=True, exist_ok=True)
            out = await anyio.open_file(path, "wb")
        while chunk := await reader.read(UPLOAD_CHUNK_BYTES):
            validator.feed(chunk)
            digest.update(chunk)
            if out is None:
                continue
            if keep_bytes is not None and validator.size > keep_bytes:
                await out.aclose()
                out = None
                path.unlink(missing_ok=True)
                keep = False
            else:
                await out.write(chunk)
        validator.finish()
        if not keep:
            raise NotKept(validator.size)
        if out is not None:
            await out.aclose()
            out = None
        completed = True
    finally:
        if out is not None:
            with anyio.CancelScope(shield=True):
                await out.aclose()
        if not completed:
            path.unlink(missing_ok=True)
    return StoredFile(key=key, stored_name=name, size=validator.size, sha256=digest.hexdigest())


def delete_file(upload_root: str | Path, key: str) -> bool:
    """Remove one stored file. Returns False (and logs) if it could not be removed.

    A file that is already gone counts as removed.
    """
    try:
        resolve(upload_root, key).unlink(missing_ok=True)
    except (OSError, ValueError):
        logger.warning("could not delete stored file", extra={"stored_key": key})
        return False
    return True


def delete_project_dir(upload_root: str | Path, owner_id: uuid.UUID, project_id: uuid.UUID) -> None:
    """Remove the (now orphaned) per-project directory with anything left in it."""
    try:
        directory = resolve(upload_root, _scope_dir(owner_id, project_id))
        shutil.rmtree(directory, ignore_errors=False)
    except FileNotFoundError:
        return
    except (OSError, ValueError):
        logger.warning(
            "could not delete project upload directory", extra={"project_id": str(project_id)}
        )
