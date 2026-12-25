"""Stop working for a client that has gone.

A server does not cancel the handler when the client disconnects, so work that holds a compute slot
or a child process would go on for nobody. `request.is_disconnected()` is not reliable behind the
request-logging middleware, so this waits for the disconnect message itself; call it only once the
body has been read.
"""

import asyncio
from collections.abc import Coroutine
from typing import Any

from starlette.requests import Request

from retrivex.errors import AppError, ErrorCode

CLIENT_CLOSED_STATUS = 499  # for the request log: nobody is left to read the answer


async def _disconnect(request: Request) -> None:
    # The middleware below answers one empty body message before it waits for the disconnect.
    while (await request.receive())["type"] != "http.disconnect":
        pass


async def while_connected[T](request: Request, work: Coroutine[Any, Any, T]) -> T:
    """`work`'s result. If the client goes first, `work` is cancelled: its wait for a slot ends and
    its child process is killed. ``work`` must hold no database session."""
    running = asyncio.create_task(work)
    gone = asyncio.create_task(_disconnect(request))
    try:
        await asyncio.wait({running, gone}, return_when=asyncio.FIRST_COMPLETED)
        if running.done():
            return running.result()
        raise AppError(
            ErrorCode.BAD_REQUEST,
            "The client closed the request",
            status_code=CLIENT_CLOSED_STATUS,
            details={"reason": "client_closed"},
        )
    finally:
        running.cancel()
        gone.cancel()
        await asyncio.gather(running, gone, return_exceptions=True)
