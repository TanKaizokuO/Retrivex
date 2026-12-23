"""Extracts one file in its own process, under resource limits (started by `ingest.isolated`).

stdin: one JSON request. stdout: one JSON answer and nothing else (stray library output is sent to
stderr, which the parent discards, so no document text reaches a log).
"""

import errno
import importlib
import json
import math
import os
import resource
import signal
import sys
from pathlib import Path
from typing import Any

from retrivex.ingest.extraction import ExtractionError, extract_file

MEMORY_STAT = Path("/proc/self/statm")
BACKSTOP_SECONDS = 5  # the parent enforces the timeout; this ends a child that outlives it
_EXTRACTORS = {"pdf": "extract_pdf", "docx": "extract_docx"}


def _limit_time(seconds: float) -> None:
    allowed = math.ceil(seconds) + BACKSTOP_SECONDS
    signal.alarm(allowed)  # default action: the process ends, even inside C code
    _, hard = resource.getrlimit(resource.RLIMIT_CPU)
    soft = allowed if hard == resource.RLIM_INFINITY else min(allowed, hard)
    resource.setrlimit(resource.RLIMIT_CPU, (soft, hard))


def _limit_memory(extra_bytes: int) -> tuple[int, int] | None:
    """Cap the address space at what is mapped now plus `extra_bytes`; returns the previous
    limit. Linux only: None, and no cap, where /proc is absent (the parent logs that)."""
    try:
        pages = int(MEMORY_STAT.read_text().split()[0])
    except OSError:
        return None
    previous = resource.getrlimit(resource.RLIMIT_AS)
    wanted = pages * resource.getpagesize() + extra_bytes
    hard = previous[1]
    soft = wanted if hard == resource.RLIM_INFINITY else min(wanted, hard)
    resource.setrlimit(resource.RLIMIT_AS, (soft, hard))
    return previous


def _out_of_memory(exc: BaseException) -> bool:
    """Parsers wrap a failed allocation in their own exceptions; look through them."""
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, MemoryError) or "Memory allocation failed" in str(current):
            return True
        if isinstance(current, OSError) and current.errno == errno.ENOMEM:
            return True
        linked = (current.__cause__, current.__context__, *current.args)
        pending.extend(e for e in linked if isinstance(e, BaseException))
    return False


def _extract(request: dict[str, Any]) -> dict[str, Any]:
    file_type = str(request["file_type"])
    # Imported before the memory cap, which is measured from the loaded interpreter.
    importlib.import_module(f"retrivex.ingest.{_EXTRACTORS.get(file_type, 'extract_text')}")
    previous = _limit_memory(int(request["max_memory_bytes"]))
    failure: dict[str, Any]
    try:
        extraction = extract_file(Path(request["path"]), file_type, str(request["filename"]))
        max_output = int(request["max_output_bytes"])
        # Characters first: encoding a text far over the cap would only waste memory.
        size = len(extraction.text)
        if size <= max_output:
            size = len(extraction.text.encode()) + len(json.dumps(extraction.metadata))
        if size > max_output:
            return {"ok": False, "kind": "output"}
        return {
            "ok": True,
            "text": extraction.text,
            "metadata": extraction.metadata,
            "page_count": extraction.page_count,
        }
    except ExtractionError as exc:
        failure = (
            {"ok": False, "kind": "memory"}
            if _out_of_memory(exc)
            else {"ok": False, "kind": "invalid", "message": str(exc)}
        )
    except RecursionError:
        failure = {"ok": False, "kind": "invalid", "message": "The file is nested too deeply"}
    except Exception as exc:  # any parser bug: the parent treats it as an unexpected failure
        failure = (
            {"ok": False, "kind": "memory"}
            if _out_of_memory(exc)
            else {"ok": False, "kind": "unexpected", "error_type": type(exc).__name__}
        )
    finally:
        if previous is not None:
            resource.setrlimit(resource.RLIMIT_AS, previous)  # room to write the answer
    return failure


def main() -> None:
    request = json.loads(sys.stdin.buffer.read())
    answer_stream = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    _limit_time(float(request["timeout_seconds"]))
    answer = _extract(request)
    with answer_stream:
        answer_stream.write(json.dumps(answer, ensure_ascii=False).encode())


if __name__ == "__main__":
    main()
