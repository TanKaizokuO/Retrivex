"""Run extraction in a killable child process with time, memory and output caps.

Parsing an uploaded file can take unbounded time and memory, so it never happens in the API or
worker process. Each file gets a fresh interpreter (`ingest.child`), started with exec, which is
safe from a threaded asyncio process. Cancelling the awaiting task kills the child.
"""

import asyncio
import contextlib
import json
import logging
import os
import signal
import sys
import weakref
from dataclasses import dataclass
from pathlib import Path

from retrivex.config import Settings
from retrivex.ingest.extraction import Extraction, ExtractionError

logger = logging.getLogger(__name__)

CHILD_MODULE = "retrivex.ingest.child"
MB = 1024 * 1024
_CHUNK = 64 * 1024
_ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "SYSTEMROOT")
BUDGET_MESSAGE = "The time limit for extracting this request's files was reached"


class ExtractionLimitError(ExtractionError):
    """The file needs more than a resource cap allows. Deterministic: never retried."""


class ExtractionCrashedError(RuntimeError):
    """The extractor failed in a way it does not handle. The job may retry."""


class ExtractionKilledError(ExtractionCrashedError):
    """The child was ended by a signal that the system or an operator sends. The job may retry;
    the message is written for the user."""


# A service stop or the system's out-of-memory killer, not something the file does every time.
_OUTSIDE_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGKILL)


@dataclass(frozen=True)
class Limits:
    timeout_seconds: float
    max_memory_mb: int
    max_output_mb: int
    max_concurrency: int

    @classmethod
    def from_settings(cls, settings: Settings) -> "Limits":
        return cls(
            timeout_seconds=settings.extraction_timeout_seconds,
            max_memory_mb=settings.extraction_max_memory_mb,
            max_output_mb=settings.extraction_max_output_mb,
            max_concurrency=settings.extraction_max_concurrency,
        )


@dataclass
class TimeBudget:
    """Extraction time left for a group of files; time spent waiting for a slot is free."""

    seconds: float


_slots: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = (
    weakref.WeakKeyDictionary()
)


def _slot(size: int) -> asyncio.Semaphore:
    """Bounds the children of this process, so memory stays within size x the memory cap."""
    loop = asyncio.get_running_loop()
    semaphore = _slots.get(loop)
    if semaphore is None:
        semaphore = _slots[loop] = asyncio.Semaphore(size)
    return semaphore


def _child_environment() -> dict[str, str]:
    """No settings or secrets: a parser needs neither."""
    env = {key: os.environ[key] for key in _ENV_KEYS if key in os.environ}
    source_root = str(Path(__file__).resolve().parents[2])
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [source_root, os.environ.get("PYTHONPATH")]))
    return env


async def extract_isolated(
    path: Path,
    file_type: str,
    original_filename: str,
    limits: Limits,
    *,
    budget: TimeBudget | None = None,
) -> Extraction:
    """`extract_file` in a child process. Raises `ExtractionError` (bad file),
    `ExtractionLimitError` (a cap was hit) or `ExtractionCrashedError` (retryable, including
    `ExtractionKilledError`)."""
    loop = asyncio.get_running_loop()
    if sys.platform != "linux":
        logger.warning("the extraction memory cap is not enforced on this platform")
    async with _slot(limits.max_concurrency):
        timeout = limits.timeout_seconds
        if budget is not None:
            if budget.seconds <= 0:
                raise ExtractionLimitError(BUDGET_MESSAGE)
            timeout = min(timeout, budget.seconds)
        request = {
            "path": str(path),
            "file_type": file_type,
            "filename": original_filename,
            "timeout_seconds": timeout,
            "max_memory_bytes": limits.max_memory_mb * MB,
            "max_output_bytes": limits.max_output_mb * MB,
        }
        started = loop.time()
        try:
            status, output = await _run(json.dumps(request).encode(), timeout, limits)
        except TimeoutError:
            if timeout < limits.timeout_seconds:
                raise ExtractionLimitError(BUDGET_MESSAGE) from None
            raise _timed_out(limits) from None
        finally:
            if budget is not None:
                budget.seconds -= loop.time() - started
    return _result(status, output, limits)


async def _run(request: bytes, seconds: float, limits: Limits) -> tuple[int, bytes]:
    """(exit status, stdout) of one child; it is dead when this returns or raises."""
    # JSON escaping can grow a byte to six; the child enforces the real cap.
    max_read = limits.max_output_mb * MB * 6 + _CHUNK
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-P",
        "-m",
        CHILD_MODULE,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=_child_environment(),
        start_new_session=True,
    )
    assert process.stdin is not None and process.stdout is not None
    try:
        async with asyncio.timeout(seconds):
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                process.stdin.write(request)
                await process.stdin.drain()
            process.stdin.close()
            output = bytearray()
            while chunk := await process.stdout.read(_CHUNK):
                output += chunk
                if len(output) > max_read:
                    raise _too_much_output(limits)
            return await process.wait(), bytes(output)
    finally:
        await asyncio.shield(_reap(process))


async def _reap(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            process.kill()
    assert process.stdout is not None
    while await process.stdout.read(_CHUNK):  # a full pipe would keep `wait` from returning
        pass
    await process.wait()


def _timed_out(limits: Limits) -> ExtractionLimitError:
    return ExtractionLimitError(
        f"Extraction took longer than {limits.timeout_seconds:g} seconds and was stopped"
    )


def _too_much_output(limits: Limits) -> ExtractionLimitError:
    return ExtractionLimitError(f"The file holds more than {limits.max_output_mb} MB of text")


def _result(status: int, output: bytes, limits: Limits) -> Extraction:
    if status < 0:
        logger.warning("extraction process was killed", extra={"status": status})
        if -status in (signal.SIGALRM, signal.SIGXCPU):
            raise _timed_out(limits)
        if -status in _OUTSIDE_SIGNALS:
            raise ExtractionKilledError(
                "Extraction did not finish: its process was ended from outside, or the file "
                f"needs more than the {limits.max_memory_mb} MB memory limit"
            )
        raise ExtractionLimitError(
            "Extraction stopped unexpectedly; the file may need more than the "
            f"{limits.max_memory_mb} MB memory limit"
        )
    try:
        answer = json.loads(output)
    except ValueError:
        raise ExtractionCrashedError(f"Extraction process exited with status {status}") from None
    if answer["ok"]:
        return Extraction(
            text=answer["text"], metadata=answer["metadata"], page_count=answer["page_count"]
        )
    kind = answer["kind"]
    if kind == "invalid":
        raise ExtractionError(answer["message"])
    if kind == "output":
        raise _too_much_output(limits)
    if kind == "memory":
        raise ExtractionLimitError(
            f"Extraction needs more than the {limits.max_memory_mb} MB memory limit"
        )
    raise ExtractionCrashedError(f"Extraction failed with {answer['error_type']}")
