"""Upload validation (F-DOC-01): type detection, content sniffing and the streaming size limit.

Pure logic: no FastAPI or database imports. The API layer turns `UploadRejected` into the error
envelope.
"""

import codecs
import re
from dataclasses import dataclass, field

UPLOAD_CHUNK_BYTES = 64 * 1024
SNIFF_BYTES = UPLOAD_CHUNK_BYTES  # text files are checked over their first 64 KiB
MAX_FILENAME_CHARS = 255
MAX_EXTENSION_CHARS = 16
LEGACY_DOC_MESSAGE = "Legacy .doc is not supported; save as .docx"

DOCUMENT_TYPES = (
    "pdf",
    "txt",
    "md",
    "docx",
    "doc",
    "html",
    "csv",
    "json",
    "xml",
    "yaml",
    "code",
    "config",
    "zip",
    "unknown",
)

_CODE_NAMES = (
    "py js ts tsx jsx java cpp c h go rs rb php swift kt scala r sql sh bash zsh ps1 css scss less"
)
_CODE_EXTENSIONS = tuple(f".{name}" for name in _CODE_NAMES.split())

_EXTENSION_GROUPS: dict[str, tuple[str, ...]] = {
    "pdf": (".pdf",),
    "txt": (".txt", ".rst", ".tex", ".rtf", ".log"),
    "md": (".md", ".markdown"),
    "docx": (".docx",),
    "doc": (".doc",),
    "html": (".html", ".htm"),
    "csv": (".csv",),
    "json": (".json",),
    "xml": (".xml",),
    "yaml": (".yaml", ".yml"),
    "code": _CODE_EXTENSIONS,
    "config": (".toml", ".ini", ".cfg", ".env", ".properties"),
    "zip": (".zip",),
}

# Appendix B.1 extension -> type.
EXTENSION_TYPES: dict[str, str] = {
    ext: doc_type for doc_type, exts in _EXTENSION_GROUPS.items() for ext in exts
}

# Types whose bytes must be UTF-8 text without NUL bytes.
TEXT_TYPES = frozenset({"txt", "md", "html", "csv", "json", "xml", "yaml", "code", "config"})
# PDF has its own signature; DOCX and ZIP are both ZIP containers.
_SIGNATURES: dict[str, tuple[bytes, str]] = {
    "pdf": (b"%PDF", "PDF"),
    "docx": (b"PK", "DOCX (a ZIP container)"),
    "zip": (b"PK", "ZIP"),
}

_STORED_EXTENSION = re.compile(r"[^a-z0-9]")
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


class UploadRejected(Exception):
    """An upload that must not be stored. `status_code` is 400, 413 or 415."""

    def __init__(self, status_code: int, reason: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.reason = reason
        self.message = message


def sanitize_filename(raw: str | None) -> str | None:
    """The display name: base name only, control characters removed, at most 255 characters.

    Returns None when nothing usable is left (the caller answers 400 "Filename is required").
    """
    if raw is None:
        return None
    name = _CONTROL_CHARS.sub("", raw).replace("\\", "/").rsplit("/", 1)[-1].strip()
    if name in ("", ".", ".."):
        return None
    if len(name) > MAX_FILENAME_CHARS:
        stem, ext = _split(name)
        keep = max(MAX_FILENAME_CHARS - len(ext), 1)
        name = (stem[:keep] + ext)[:MAX_FILENAME_CHARS]
    return name


def _split(name: str) -> tuple[str, str]:
    """(stem, extension) where a dotfile such as `.env` is all extension."""
    index = name.rfind(".")
    if index < 0 or index == len(name) - 1:
        return name, ""
    return name[:index], name[index:]


def file_extension(filename: str) -> str:
    """Lower-cased extension with its dot, or an empty string."""
    return _split(filename)[1].lower()


def detect_file_type(filename: str) -> str:
    """Type from the extension only (F-DOC-01); unknown extensions are accepted as `unknown`."""
    return EXTENSION_TYPES.get(file_extension(filename), "unknown")


def storage_extension(filename: str) -> str:
    """The extension that is safe to append to a stored name: `.` plus at most 16 [a-z0-9]."""
    ext = _STORED_EXTENSION.sub("", file_extension(filename))[:MAX_EXTENSION_CHARS]
    return f".{ext}" if ext else ""


def check_not_legacy_doc(file_type: str) -> None:
    """Legacy .doc is rejected before the body is read (D22)."""
    if file_type == "doc":
        raise UploadRejected(415, "legacy_doc", LEGACY_DOC_MESSAGE)


@dataclass
class UploadValidator:
    """Feed the body piece by piece; raises `UploadRejected` as soon as a rule is broken.

    The size limit is enforced while streaming. Content is checked on the first bytes only:
    the PDF/ZIP/DOCX signature, or UTF-8 decodability and no NUL bytes for text types.
    """

    file_type: str
    max_bytes: int
    size: int = 0
    _head: bytearray = field(default_factory=bytearray)
    _signature_checked: bool = False
    _sniffed: int = 0
    _decoder: codecs.IncrementalDecoder = field(
        default_factory=lambda: codecs.getincrementaldecoder("utf-8-sig")(errors="strict")
    )

    def feed(self, chunk: bytes) -> None:
        self.size += len(chunk)
        if self.size > self.max_bytes:
            limit_mb = self.max_bytes / (1024 * 1024)
            raise UploadRejected(
                413,
                "file_too_large",
                f"File exceeds the maximum upload size of {limit_mb:g} MB",
            )
        self._check_signature(chunk)
        self._check_text(chunk)

    def finish(self) -> None:
        """Called once the body has ended."""
        if self.size == 0:
            raise UploadRejected(400, "empty_file", "File is empty")
        if self.file_type in _SIGNATURES and not self._signature_checked:
            self._verify_signature()  # body shorter than the signature
        if self.file_type in TEXT_TYPES and self._sniffed < SNIFF_BYTES:
            self._decode(b"", final=True)

    def _check_signature(self, chunk: bytes) -> None:
        if self.file_type not in _SIGNATURES or self._signature_checked:
            return
        signature, _ = _SIGNATURES[self.file_type]
        self._head.extend(chunk[: len(signature)])
        if len(self._head) >= len(signature):
            self._verify_signature()

    def _verify_signature(self) -> None:
        signature, label = _SIGNATURES[self.file_type]
        self._signature_checked = True
        if not bytes(self._head).startswith(signature):
            raise UploadRejected(
                400,
                "invalid_content",
                f"File content is not a valid {label} (wrong signature bytes)",
            )

    def _check_text(self, chunk: bytes) -> None:
        if self.file_type not in TEXT_TYPES or self._sniffed >= SNIFF_BYTES:
            return
        window = chunk[: SNIFF_BYTES - self._sniffed]
        self._sniffed += len(window)
        if b"\x00" in window:
            raise UploadRejected(
                400, "invalid_content", "File is not a text file (it contains NUL bytes)"
            )
        self._decode(window, final=False)

    def _decode(self, data: bytes, *, final: bool) -> None:
        try:
            self._decoder.decode(data, final=final)
        except UnicodeDecodeError as exc:
            raise UploadRejected(400, "invalid_content", "File is not valid UTF-8 text") from exc
