"""Small files that cost far more to extract than to upload, built on the fly."""

import io
import struct
import zipfile
import zlib

import docx
from reportlab.pdfgen import canvas


def slow_pdf(lines: int = 150) -> bytes:
    """A line grid: table detection grows roughly with the fourth power of `lines`.

    The lines are 4 points apart, past the table finder's snapping distance of 3.
    """
    side = lines * 4
    buffer = io.BytesIO()
    page = canvas.Canvas(buffer, pagesize=(side + 40, side + 80))
    page.drawString(20, side + 60, "grid")
    for i in range(lines):
        offset = 20 + i * 4
        page.line(20, offset, side + 20, offset)
        page.line(offset, 20, offset, side + 20)
    page.showPage()
    page.save()
    return buffer.getvalue()


def _docx_with(document_xml_edit: tuple[str, str], *, table: bool = False) -> bytes:
    document = docx.Document()
    if table:
        document.add_table(rows=1, cols=1).cell(0, 0).text = "cell"
    else:
        document.add_paragraph("MARKER")
    source = io.BytesIO()
    document.save(source)
    target = io.BytesIO()
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = src.read(item)
            if item.filename == "word/document.xml":
                old, new = document_xml_edit
                text = data.decode()
                assert old in text
                data = text.replace(old, new, 1).encode()
            dst.writestr(item.filename, data)
    return target.getvalue()


def wide_docx(span: int = 1_000_000) -> bytes:
    """One cell claiming to span a million columns: python-docx expands every one."""
    return _docx_with(("<w:tcPr>", f'<w:tcPr><w:gridSpan w:val="{span}"/>'), table=True)


def inflating_docx(megabytes: int = 40) -> bytes:
    """A few dozen kilobytes that inflate to `megabytes` of XML, many times that once parsed."""
    run = "<w:t>x</w:t>" * (megabytes * 1024 * 1024 // 12)
    return _docx_with(("<w:t>MARKER</w:t>", run))


def indented_json(depth: int = 400, leaves: int = 2000) -> bytes:
    """A few kilobytes whose indented form is megabytes."""
    return ("[" * depth + ",".join("1" * leaves) + "]" * depth).encode()


def deep_json(depth: int = 100_000) -> bytes:
    return ("[" * depth + "]" * depth).encode()


def corrupt_zip(compression: int) -> bytes:
    """`good.txt` and `bad.txt`, the second with its compressed stream overwritten."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as zf:
        zf.writestr("bad.txt", "".join(f"line {i}\n" for i in range(2000)))
        zf.writestr("good.txt", "This entry is fine.\n")
        info = zf.getinfo("bad.txt")
    data = bytearray(buffer.getvalue())
    start = info.header_offset + 30 + len(info.filename)
    # Past the LZMA properties header, so the failure comes from the decompressor itself.
    for i in range(start + 12, start + info.compress_size):
        data[i] = 0xFF
    return bytes(data)


def lying_zip(compression: int, real_mb: int = 8, name: str = "a.txt") -> bytes:
    """One entry that really holds `real_mb` of zeros but declares the 10 bytes of its head."""
    head = b"hello text"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression) as zf, zf.open(name, "w") as out:
        out.write(head)
        for _ in range(real_mb):
            out.write(b"\0" * (1024 * 1024))
    data = bytearray(buffer.getvalue())
    for signature, crc_at in ((b"PK\x03\x04", 14), (b"PK\x01\x02", 16)):
        at = data.find(signature)
        struct.pack_into("<I", data, at + crc_at, zlib.crc32(head))
        struct.pack_into("<I", data, at + crc_at + 8, len(head))  # uncompressed size
    return bytes(data)


def empty_entries_zip(count: int, prefix: str = "f") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for i in range(count):
            zf.writestr(f"{prefix}{i}", b"")
    return buffer.getvalue()


def _good_and(name: str) -> bytearray:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("good.txt", "This entry is fine.\n")
        zf.writestr(name, "x")
    return bytearray(buffer.getvalue())


def unsupported_version_zip() -> bytes:
    """The central directory asks for ZIP version 9.9."""
    data = _good_and("b.txt")
    data[data.rfind(b"PK\x01\x02") + 6] = 99
    return bytes(data)


def bad_utf8_name_zip(*, local_only: bool) -> bytes:
    """A name flagged UTF-8 that is not: in the local header only, or in both headers."""
    data = _good_and("bq.txt")
    signatures = [(b"PK\x03\x04", 6, 30)]
    if not local_only:
        signatures.append((b"PK\x01\x02", 8, 46))
    for signature, flags_at, name_at in signatures:
        at = data.rfind(signature)
        data[at + flags_at + 1] |= 0x08
        data[at + name_at] = 0xFF
    return bytes(data)


def damaged_docx(kind: str) -> bytes:
    """A DOCX whose document XML is cut short (`xml`) or whose deflate stream is (`deflate`)."""
    document = docx.Document()
    document.add_paragraph("hi " * 500)
    source = io.BytesIO()
    document.save(source)
    target = io.BytesIO()
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = src.read(item)
            if item.filename == "word/document.xml" and kind == "xml":
                data = data[: len(data) // 2]
            dst.writestr(item.filename, data)
        info = dst.getinfo("word/document.xml")
    damaged = bytearray(target.getvalue())
    if kind == "deflate":
        start = info.header_offset + 30 + len(info.filename)
        damaged[start : start + 40] = b"\xff" * 40
    return bytes(damaged)
