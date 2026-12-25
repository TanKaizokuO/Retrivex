"""Extracts one file in its own process, under resource limits (started by `ingest.isolated`).

stdin: one JSON request. stdout: one JSON answer and nothing else (stray library output is sent to
stderr, which the parent discards, so no document text reaches a log).
"""

import importlib
import json
import sys
from pathlib import Path
from typing import Any

from retrivex.ingest.extraction import ExtractionError, extract_file
from retrivex.isolation import (
    answer_stream,
    lift_memory_limit,
    limit_memory,
    limit_time,
    out_of_memory,
)

_EXTRACTORS = {"pdf": "extract_pdf", "docx": "extract_docx"}


def _extract(request: dict[str, Any]) -> dict[str, Any]:
    file_type = str(request["file_type"])
    # Imported before the memory cap, which is measured from the loaded interpreter.
    importlib.import_module(f"retrivex.ingest.{_EXTRACTORS.get(file_type, 'extract_text')}")
    previous = limit_memory(int(request["max_memory_bytes"]))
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
            if out_of_memory(exc)
            else {"ok": False, "kind": "invalid", "message": str(exc)}
        )
    except RecursionError:
        failure = {"ok": False, "kind": "invalid", "message": "The file is nested too deeply"}
    except Exception as exc:  # any parser bug: the parent treats it as an unexpected failure
        failure = (
            {"ok": False, "kind": "memory"}
            if out_of_memory(exc)
            else {"ok": False, "kind": "unexpected", "error_type": type(exc).__name__}
        )
    finally:
        lift_memory_limit(previous)
    return failure


def main() -> None:
    request = json.loads(sys.stdin.buffer.read())
    stream = answer_stream()
    limit_time(float(request["timeout_seconds"]))
    answer = _extract(request)
    with stream:
        stream.write(json.dumps(answer, ensure_ascii=False).encode())


if __name__ == "__main__":
    main()
