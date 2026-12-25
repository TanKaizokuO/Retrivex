"""Analysis and chunking of already extracted text, without stalling the server.

Text work is CPU-bound Python: in a thread it holds the interpreter lock, has no time limit and
cannot be stopped. So inputs over `INLINE_MAX_CHARS` run in a child process (`compute_child`) with
time and memory caps, killed when the caller is cancelled; smaller ones run in a worker thread,
where they end in well under a second. Both paths call the same functions, so results are equal.

One user has one child at a time (`isolation.turn`): a request waits `compute_wait_seconds` for its
turn and is then told the server is busy, a job waits as long as it must. Waiting is not part of
the child's time limit.

The child gets no settings and no environment beyond what `isolation.child_environment` keeps: the
request carries the technique vocabulary and the few settings the engine reads.
"""

import contextlib
import dataclasses
import json
import logging
import os
import signal
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

import anyio

from retrivex import isolation
from retrivex.analysis import report
from retrivex.analysis.profile import TextTooLarge, profile_text
from retrivex.chunking.base import Chunk, ChunkConfig, ChunkingContext, ChunkingError
from retrivex.chunking.registry import chunk_text
from retrivex.config import Settings
from retrivex.errors import AppError, ErrorCode
from retrivex.recommend import vocabulary

logger = logging.getLogger(__name__)

CHILD_MODULE = "retrivex.compute_child"
BUSY_MESSAGE = "The server is busy with other large texts; try again in a moment"
BUSY_RETRY_SECONDS = 10
# A chunking answer is offsets and metadata, so it gets far less than the child's memory: the
# largest ordinary one for a document of the extraction limit is about 150 MB.
CHUNK_ANSWER_MAX_MB = 256
INLINE_MAX_CHARS = 200_000
# Every setting the engine and the report read through `Vocabulary.settings`.
ENGINE_SETTINGS = (
    "default_embedding_model",
    "bench_results_dir",
    "llm_model",
    "contextual_max_doc_chars",
)
# Where an NLI model is cached; a child needs no other variable to load it (and gets no token).
_MODEL_CACHE_KEYS = (
    "HF_HOME",
    "HF_HUB_CACHE",
    "HF_HUB_OFFLINE",
    "TRANSFORMERS_CACHE",
    "TRANSFORMERS_OFFLINE",
    "XDG_CACHE_HOME",
)


class ComputeLimitError(ValueError):
    """The text needs more time or memory than allowed. Deterministic: never retried."""


class ChunkingLimitError(ChunkingError):
    """A document needs more time or memory to chunk than allowed."""


class ComputeFailedError(RuntimeError):
    """The child failed in a way it does not handle. Carries the error's type name only."""


# -- public ---------------------------------------------------------------------------------------


async def analyze_corpus(
    settings: Settings,
    sources: Sequence[report.Source],
    *,
    priority: str,
    budget: str,
    file_count: int | None = None,
) -> dict[str, Any]:
    """`report.analyze_corpus` with the server's vocabulary."""
    if sum(len(s.text) for s in sources) <= INLINE_MAX_CHARS:
        inline: dict[str, Any] = await anyio.to_thread.run_sync(
            lambda: report.analyze_corpus(
                sources,
                enable_nli=settings.enable_nli,
                vocabulary=vocabulary.build(settings),
                file_count=file_count,
                priority=priority,
                budget=budget,
            )
        )
        return inline
    return await _analysis(
        settings,
        "analyze_corpus",
        lambda: {
            "sources": [dataclasses.asdict(s) for s in sources],
            "file_count": file_count,
            "priority": priority,
            "budget": budget,
        },
    )


async def analyze_text(
    settings: Settings, name: str, text: str, *, priority: str, budget: str
) -> dict[str, Any]:
    """`report.analyze_text` with the server's vocabulary."""
    if len(text) <= INLINE_MAX_CHARS:
        inline: dict[str, Any] = await anyio.to_thread.run_sync(
            lambda: report.analyze_text(
                name,
                text,
                enable_nli=settings.enable_nli,
                vocabulary=vocabulary.build(settings),
                priority=priority,
                budget=budget,
            )
        )
        return inline
    return await _analysis(
        settings,
        "analyze_text",
        lambda: {"name": name, "text": text, "priority": priority, "budget": budget},
    )


async def profile_of(settings: Settings, text: str, doc_type: str | None) -> dict[str, Any]:
    """`profile_text`."""
    if len(text) <= INLINE_MAX_CHARS:
        inline: dict[str, Any] = await anyio.to_thread.run_sync(
            lambda: profile_text(text, doc_type, enable_nli=settings.enable_nli)
        )
        return inline
    return await _analysis(
        settings,
        "profile_text",
        lambda: {"text": text, "doc_type": doc_type},
        with_vocabulary=False,
    )


async def chunk_plain(
    settings: Settings,
    text: str,
    config: ChunkConfig,
    *,
    title: str | None,
    metadata: dict[str, Any],
) -> list[Chunk]:
    """`chunk_text` for a strategy that needs neither an embedder nor an LLM."""
    if len(text) <= INLINE_MAX_CHARS:
        context = ChunkingContext(title=title, metadata=metadata)
        return await anyio.to_thread.run_sync(chunk_text, text, config, context)
    answer = await _in_child(
        settings,
        "chunk",
        lambda: {
            "text": text,
            "config": config.model_dump(mode="json"),
            "title": title,
            "metadata": metadata,
        },
        seconds=settings.chunking_timeout_seconds,
        memory_mb=settings.compute_max_memory_mb,
        limit=ChunkingLimitError,
        what="Chunking this document",
        answer_mb=min(CHUNK_ANSWER_MAX_MB, settings.compute_max_memory_mb),
        oversized="Chunking this document gives more chunk data than can be handled; "
        "use a larger chunk size",
    )
    return await anyio.to_thread.run_sync(_chunks, text, answer)


# -- plumbing -------------------------------------------------------------------------------------


def _chunks(text: str, answer: dict[str, Any]) -> list[Chunk]:
    """The child sends spans; a chunk's text is sent only when it is not that slice."""
    strings: list[str] = answer["strings"]

    def read(value: Any) -> Any:  # undoes `compute_child._packed`
        if isinstance(value, list):
            return strings[value[0]]
        if isinstance(value, dict):
            if "l" in value:
                return [read(item) for item in value["l"]]
            return {key: read(item) for key, item in value["d"].items()}
        return value

    return [
        Chunk(
            text=own[0] if own else text[start:end],
            start_char=start,
            end_char=end,
            index=index,
            metadata={key: read(value) for key, value in meta.items()},
        )
        for index, (start, end, meta, *own) in enumerate(answer["spans"])
    ]


@contextlib.asynccontextmanager
async def _turn(settings: Settings) -> AsyncIterator[None]:
    held = False
    try:
        async with isolation.turn("compute", settings.compute_max_concurrency):
            held = True
            yield
    except TimeoutError:
        if held:  # not the wait for a turn
            raise
        raise AppError(
            ErrorCode.RATE_LIMIT_EXCEEDED,
            BUSY_MESSAGE,
            details={"reason": "busy"},
            headers={"Retry-After": str(BUSY_RETRY_SECONDS)},
        ) from None


async def _analysis(
    settings: Settings,
    task: str,
    arguments: Callable[[], dict[str, Any]],
    *,
    with_vocabulary: bool = True,
) -> dict[str, Any]:
    def request() -> dict[str, Any]:
        sent = {**arguments(), "enable_nli": settings.enable_nli}
        if with_vocabulary:
            built = vocabulary.build(settings)
            sent["techniques"] = [dataclasses.asdict(t) for t in built.techniques]
            sent["settings"] = {key: getattr(settings, key) for key in ENGINE_SETTINGS}
        return sent

    result: dict[str, Any] = await _in_child(
        settings,
        task,
        request,
        seconds=settings.analysis_timeout_seconds,
        # An NLI model maps more than any sensible cap; the time cap stays.
        memory_mb=0 if settings.enable_nli else settings.compute_max_memory_mb,
        limit=ComputeLimitError,
        what="Analysing this text",
        answer_mb=settings.compute_max_memory_mb,
    )
    return result


async def _in_child(
    settings: Settings,
    task: str,
    arguments: Callable[[], dict[str, Any]],
    *,
    seconds: float,
    memory_mb: int,
    limit: type[ComputeLimitError] | type[ChunkingLimitError],
    what: str,
    answer_mb: int,
    oversized: str | None = None,
) -> Any:
    too_slow = f"{what} took longer than {seconds:g} seconds and was stopped"
    too_big = f"{what} needs more than the {settings.compute_max_memory_mb} MB memory limit"

    def encode() -> bytes:
        request = {
            **arguments(),
            "task": task,
            "timeout_seconds": seconds,
            "max_memory_bytes": memory_mb * isolation.MB,
        }
        # A JSON body may hold lone surrogates; `json.loads` of bytes reads them back.
        return json.dumps(request, ensure_ascii=False).encode("utf-8", "surrogatepass")

    async with _turn(settings):
        payload = await anyio.to_thread.run_sync(encode)
        try:
            status, output = await isolation.run_child(
                CHILD_MODULE,
                payload,
                seconds=seconds,
                max_read=answer_mb * isolation.MB,
                extra_env={k: os.environ[k] for k in _MODEL_CACHE_KEYS if k in os.environ}
                if settings.enable_nli
                else None,
            )
        except TimeoutError:
            raise limit(too_slow) from None
        except isolation.OutputTooLarge:
            raise limit(oversized or too_big) from None
    if status < 0:
        logger.warning("compute process was killed", extra={"status": status})
        if -status in isolation.TIME_SIGNALS:
            raise limit(too_slow)
        if -status in (signal.SIGTERM, signal.SIGINT):
            raise ComputeFailedError("The compute process was ended from outside")
        raise limit(
            f"{what} stopped unexpectedly; it may need more than the "
            f"{settings.compute_max_memory_mb} MB memory limit"
        )
    try:
        answer = await anyio.to_thread.run_sync(json.loads, output)
    except ValueError:
        raise ComputeFailedError(f"The compute process exited with status {status}") from None
    if answer["ok"]:
        return answer["result"]
    kind = answer["kind"]
    if kind == "memory":
        raise limit(too_big)
    if kind == "chunking":
        raise ChunkingError(answer["message"])
    if kind == "text_too_large":
        raise TextTooLarge(answer["message"])
    raise ComputeFailedError(f"{what} failed with {answer['error_type']}")
