"""Keep database values out of logs, responses and stored errors.

`hide_parameters=True` removes bound values from SQLAlchemy's own text, but the driver's message
and `DETAIL` still quote them (`Key (email)=(...) already exists`, `invalid input for query
argument $1: ...`). So for a database error only exception types, SQLSTATE codes and stack frames
are ever rendered, never a message.
"""

import logging
import traceback
from collections.abc import Iterator

from sqlalchemy.exc import StatementError

_DRIVER_MODULES = ("asyncpg", "sqlalchemy.dialects")


def _links(exc: BaseException) -> Iterator[BaseException]:
    """`exc`, its causes and contexts, and the members of exception groups, each once."""
    seen: set[int] = set()
    stack = [exc]
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        if isinstance(current, BaseExceptionGroup):
            stack.extend(current.exceptions)
        stack.extend(e for e in (current.__cause__, current.__context__) if e is not None)


def is_database_error(exc: BaseException) -> bool:
    """Whether any exception in the chain can quote statement values."""
    return any(
        isinstance(e, StatementError) or type(e).__module__.startswith(_DRIVER_MODULES)
        for e in _links(exc)
    )


def describe_database_error(exc: BaseException) -> str:
    """Type and SQLSTATE only."""
    code = getattr(getattr(exc, "orig", exc), "sqlstate", None)
    suffix = f" (SQLSTATE {code})" if isinstance(code, str) else ""
    return f"{type(exc).__name__}{suffix}: database error"


def safe_traceback(exc: BaseException) -> str:
    """Stack frames and types of every link in the chain, without any message."""
    parts = []
    for link in _links(exc):
        frames = "".join(traceback.format_list(traceback.extract_tb(link.__traceback__)))
        parts.append(f"Traceback (most recent call last):\n{frames}{describe_database_error(link)}")
    return "\n\n".join(parts)


def _clean(value: object) -> object:
    if isinstance(value, BaseException) and is_database_error(value):
        return describe_database_error(value)
    return value


class ScrubDatabaseErrors(logging.Filter):
    """Rewrite a record that carries a database error, whichever formatter prints it."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _clean(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_clean(a) for a in record.args)
        exc = record.exc_info[1] if record.exc_info else None
        if exc is not None and is_database_error(exc):
            record.exc_text = safe_traceback(exc)
            record.exc_info = None
        return True
