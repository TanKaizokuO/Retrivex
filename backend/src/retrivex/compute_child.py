"""Analyses or chunks one large text in its own process (started by `retrivex.compute`).

stdin: one JSON request with a `task`, its arguments and its caps. stdout: one JSON answer and
nothing else. An answer never quotes the text outside the result itself.
"""

import json
import sys
from collections.abc import Callable
from typing import Any

from retrivex.isolation import (
    answer_stream,
    lift_memory_limit,
    limit_memory,
    limit_time,
    out_of_memory,
)

# Each builder imports what its task needs and returns the work, so that the memory cap is measured
# from the loaded interpreter.
Work = Callable[[], Any]


def _vocabulary(request: dict[str, Any]) -> Any:
    """The parent's vocabulary: this process has no settings of its own."""
    from retrivex.config import Settings
    from retrivex.recommend.vocabulary import Technique, Vocabulary

    techniques = [Technique(**{**t, "aliases": tuple(t["aliases"])}) for t in request["techniques"]]
    # `model_construct` reads neither the environment nor a `.env` file.
    return Vocabulary(techniques, Settings.model_construct(**request["settings"]))


def _analyze_corpus(request: dict[str, Any]) -> Work:
    from retrivex.analysis import report

    vocabulary = _vocabulary(request)
    sources = [report.Source(**s) for s in request["sources"]]
    return lambda: report.analyze_corpus(
        sources,
        enable_nli=request["enable_nli"],
        vocabulary=vocabulary,
        file_count=request["file_count"],
        priority=request["priority"],
        budget=request["budget"],
    )


def _analyze_text(request: dict[str, Any]) -> Work:
    from retrivex.analysis import report

    vocabulary = _vocabulary(request)
    return lambda: report.analyze_text(
        request["name"],
        request["text"],
        enable_nli=request["enable_nli"],
        vocabulary=vocabulary,
        priority=request["priority"],
        budget=request["budget"],
    )


def _profile_text(request: dict[str, Any]) -> Work:
    from retrivex.analysis.profile import profile_text

    return lambda: profile_text(
        request["text"], request["doc_type"], enable_nli=request["enable_nli"]
    )


def _chunk(request: dict[str, Any]) -> Work:
    from retrivex.chunking.base import ChunkConfig, ChunkingContext
    from retrivex.chunking.registry import chunk_text

    text = request["text"]
    config = ChunkConfig.model_validate(request["config"])
    context = ChunkingContext(title=request["title"], metadata=request["metadata"])

    def work() -> dict[str, Any]:
        strings: dict[str, int] = {}  # each is sent once: every part of a section repeats them
        spans: list[list[Any]] = []
        for chunk in chunk_text(text, config, context):
            metadata = {key: _packed(value, strings) for key, value in chunk.metadata.items()}
            span = [chunk.start_char, chunk.end_char, metadata]
            if chunk.text != text[chunk.start_char : chunk.end_char]:
                span.append(chunk.text)
            spans.append(span)
        return {"strings": list(strings), "spans": spans}

    return work


def _packed(value: Any, strings: dict[str, int]) -> Any:
    """A metadata value with its strings as references: `[i]` is a string, `{"l": …}` a list and
    `{"d": …}` a mapping; `compute` reads them back."""
    if isinstance(value, str):
        return [strings.setdefault(value, len(strings))]
    if isinstance(value, (list, tuple)):
        return {"l": [_packed(item, strings) for item in value]}
    if isinstance(value, dict):
        return {"d": {key: _packed(item, strings) for key, item in value.items()}}
    return value


TASKS: dict[str, Callable[[dict[str, Any]], Work]] = {
    "analyze_corpus": _analyze_corpus,
    "analyze_text": _analyze_text,
    "profile_text": _profile_text,
    "chunk": _chunk,
}


def _failure(exc: Exception) -> dict[str, Any]:
    from retrivex.analysis.profile import TextTooLarge
    from retrivex.chunking.base import ChunkingError

    if out_of_memory(exc):
        return {"ok": False, "kind": "memory"}
    # These two messages are written for the user and hold no text.
    if isinstance(exc, ChunkingError):
        return {"ok": False, "kind": "chunking", "message": str(exc)}
    if isinstance(exc, TextTooLarge):
        return {"ok": False, "kind": "text_too_large", "message": str(exc)}
    return {"ok": False, "kind": "unexpected", "error_type": type(exc).__name__}


def _answer(request: dict[str, Any]) -> bytes:
    work = TASKS[request["task"]](request)
    cap = int(request["max_memory_bytes"])
    previous = limit_memory(cap) if cap else None
    try:
        answer: dict[str, Any] = {"ok": True, "result": work()}
        return json.dumps(answer, ensure_ascii=False).encode("utf-8", "surrogatepass")
    except Exception as exc:  # the parent treats an unknown one as an unexpected failure
        lift_memory_limit(previous)  # room to write the answer
        return json.dumps(_failure(exc)).encode()


def main() -> None:
    request = json.loads(sys.stdin.buffer.read())
    stream = answer_stream()
    limit_time(float(request["timeout_seconds"]))
    answer = _answer(request)
    with stream:
        stream.write(answer)


if __name__ == "__main__":
    main()
