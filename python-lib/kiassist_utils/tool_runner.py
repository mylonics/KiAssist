"""Run chat tools off the event loop, so that Stop always works.

The MCP tools are ordinary blocking functions.  Run on the event loop, one
slow ERC or download would freeze every other part of the chat, Stop included.
Each tool therefore gets its own thread, and the chat waits for either the
result or the user's Stop.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from concurrent.futures import Future
from typing import Any, Awaitable, Callable, Tuple

from .cancellation import Cancelled, cancel_scope
from .tool_policy import Access

logger = logging.getLogger(__name__)

#: A coroutine function that runs one tool: ``(name, arguments) -> (text, is_error)``.
ToolFunction = Callable[[str, dict], Awaitable[Tuple[str, bool]]]

_POLL_SECONDS = 0.1
#: Time a tool gets to finish by itself after Stop.
_GRACE_SECONDS = 1.0

STOPPED = "Stopped by the user."
STOPPED_WHILE_WRITING = (
    "Stopped by the user while the change was being made. It may still have been "
    "completed: read the file again before relying on its contents."
)


class ToolRunner:
    """Runs tools on worker threads, one change at a time."""

    def __init__(self) -> None:
        # A stopped change may still be finishing.  The next one waits for it,
        # so two changes never write the same file together.
        self._write_lock = threading.Lock()

    async def run(
        self,
        function: ToolFunction,
        name: str,
        arguments: dict,
        access: Access,
        cancel: threading.Event,
    ) -> Tuple[str, bool]:
        """Run a tool and return ``(text, is_error)``; returns early on *cancel*."""
        writes = access is not Access.READ
        started = threading.Event()

        def work() -> Tuple[str, bool]:
            if not writes:
                started.set()
                with cancel_scope(cancel):
                    return asyncio.run(function(name, arguments))
            with self._write_lock:
                if cancel.is_set():
                    return STOPPED, True
                started.set()
                with cancel_scope(cancel):
                    return asyncio.run(function(name, arguments))

        task = asyncio.wrap_future(_start(work, name))
        waited = 0.0
        while not task.done():
            await asyncio.wait({task}, timeout=_POLL_SECONDS)
            if cancel.is_set() and not task.done():
                if waited >= _GRACE_SECONDS or not started.is_set():
                    # The thread cannot be ended from outside; its result is
                    # dropped when it arrives.
                    task.add_done_callback(_log_late_result)
                    late_write = writes and started.is_set()
                    return (STOPPED_WHILE_WRITING if late_write else STOPPED), True
                waited += _POLL_SECONDS
        try:
            return task.result()
        except Cancelled:
            return STOPPED, True


def _start(work: Callable[[], Any], name: str) -> "Future[Any]":
    """Run *work* on a daemon thread, which never keeps the app from closing."""
    future: "Future[Any]" = Future()

    def target() -> None:
        try:
            future.set_result(work())
        except BaseException as exc:  # noqa: BLE001 - handed to the waiter
            future.set_exception(exc)

    threading.Thread(target=target, name=f"tool-{name}", daemon=True).start()
    return future


def _log_late_result(task: "asyncio.Future[Any]") -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.warning("A stopped tool failed afterwards: %s", task.exception())
