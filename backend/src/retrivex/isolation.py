"""Process plumbing for work that must be killable: extraction, analysis and chunking.

Each piece of work gets a fresh interpreter, started with exec (safe from a threaded asyncio
process), in its own session, with no settings or secrets in its environment. The request goes in on
stdin and the answer comes back on stdout, both as JSON, and the process is dead when `run_child`
returns or raises (cancelling the caller kills it). `slot` bounds how many of one pool run at once
in this process; `turn` also lets one caller hold only one of them and bounds how long a request
waits.

The lower half is for the child: the caps it puts on itself and the clean stdout it answers on.
Standard library only, so that starting a child stays cheap.
"""

import asyncio
import contextlib
import dataclasses
import errno
import math
import os
import resource
import signal
import sys
import weakref
from collections.abc import AsyncIterator, Hashable, Mapping
from contextvars import ContextVar
from pathlib import Path
from typing import BinaryIO

MB = 1024 * 1024
_CHUNK = 64 * 1024
_ENV_KEYS = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "SYSTEMROOT")

# A service stop or the system's out-of-memory killer, not something the input does every time.
OUTSIDE_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGKILL)
# The child's own alarm and CPU limit.
TIME_SIGNALS = (signal.SIGALRM, signal.SIGXCPU)

MEMORY_STAT = Path("/proc/self/statm")
BACKSTOP_SECONDS = 5  # the parent enforces the timeout; this ends a child that outlives it


class OutputTooLarge(Exception):
    """The child wrote more than the caller was prepared to read; it has been killed."""


_slots: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Semaphore]]" = (
    weakref.WeakKeyDictionary()
)


def slot(pool: str, size: int) -> asyncio.Semaphore:
    """Bounds this process's children of one pool, so memory stays within size x the memory cap.
    The first call of a pool on an event loop fixes its size."""
    pools = _slots.setdefault(asyncio.get_running_loop(), {})
    semaphore = pools.get(pool)
    if semaphore is None:
        semaphore = pools[pool] = asyncio.Semaphore(size)
    return semaphore


@dataclasses.dataclass(frozen=True)
class Caller:
    """Who the work of this task is for."""

    owner: Hashable
    wait_seconds: float | None  # None: wait as long as it takes (a background job)


_caller: ContextVar[Caller | None] = ContextVar("isolation_caller", default=None)


def set_caller(owner: Hashable, *, wait_seconds: float | None) -> None:
    """For this task and those it starts. Without a caller (the command line), `turn` is `slot`."""
    _caller.set(Caller(owner, wait_seconds))


@dataclasses.dataclass
class _Own:
    lock: asyncio.Lock = dataclasses.field(default_factory=asyncio.Lock)
    users: int = 0  # holding or waiting; the entry is dropped with the last one


_own: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple[str, Hashable], _Own]]" = (
    weakref.WeakKeyDictionary()
)


@contextlib.asynccontextmanager
async def _one_of(pool: str, owner: Hashable) -> AsyncIterator[None]:
    owners = _own.setdefault(asyncio.get_running_loop(), {})
    own = owners.setdefault((pool, owner), _Own())
    own.users += 1
    try:
        async with own.lock:
            yield
    finally:
        own.users -= 1
        if not own.users:
            del owners[pool, owner]


@contextlib.asynccontextmanager
async def turn(pool: str, size: int) -> AsyncIterator[None]:
    """A `slot` for the current caller, who holds at most one of the pool at a time. The caller's
    own place is taken first, so that waiting for it keeps no slot from anyone else.

    Raises `TimeoutError` when the caller's wait is over before both are taken."""
    caller = _caller.get()
    async with contextlib.AsyncExitStack() as held:
        async with asyncio.timeout(caller.wait_seconds if caller else None):
            if caller:
                await held.enter_async_context(_one_of(pool, caller.owner))
            await held.enter_async_context(slot(pool, size))
        yield


def child_environment(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """No settings or secrets: a child is told what it needs in its request."""
    env = {key: os.environ[key] for key in _ENV_KEYS if key in os.environ}
    env.update(extra or {})
    source_root = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [source_root, os.environ.get("PYTHONPATH")]))
    return env


async def run_child(
    module: str,
    request: bytes,
    *,
    seconds: float,
    max_read: int,
    extra_env: Mapping[str, str] | None = None,
) -> tuple[int, bytes]:
    """(exit status, stdout) of ``python -m module`` given ``request``.

    Raises `TimeoutError` after ``seconds`` and `OutputTooLarge` past ``max_read`` bytes of output;
    the child is dead when this returns or raises."""
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-P",
        "-m",
        module,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=child_environment(extra_env),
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
                    raise OutputTooLarge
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


def answer_stream() -> BinaryIO:
    """In a child: the real stdout for the one answer. Anything else written to stdout afterwards
    goes to stderr, which the parent discards, so no document text reaches a log."""
    stream = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    return stream


def limit_time(seconds: float) -> None:
    allowed = math.ceil(seconds) + BACKSTOP_SECONDS
    signal.alarm(allowed)  # default action: the process ends, even inside C code
    _, hard = resource.getrlimit(resource.RLIMIT_CPU)
    soft = allowed if hard == resource.RLIM_INFINITY else min(allowed, hard)
    resource.setrlimit(resource.RLIMIT_CPU, (soft, hard))


def limit_memory(extra_bytes: int) -> tuple[int, int] | None:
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


def lift_memory_limit(previous: tuple[int, int] | None) -> None:
    """Undo `limit_memory`, to make room to write the answer."""
    if previous is not None:
        resource.setrlimit(resource.RLIMIT_AS, previous)


def out_of_memory(exc: BaseException) -> bool:
    """Libraries wrap a failed allocation in their own exceptions; look through them."""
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
