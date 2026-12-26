"""Run chat tools off the event loop, so that Stop always works.

The MCP tools are ordinary blocking functions.  Run on the event loop, one
slow ERC or download would freeze every other part of the chat, Stop included.
Each tool therefore gets its own thread, and the chat waits for either the
result or the user's Stop.

A model often asks for several things at once.  Those that only read run at the
same time, see :func:`run_round`.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import threading
from concurrent.futures import Future
from typing import Any, Awaitable, Callable, List, Optional, Sequence, Tuple, TypeVar

from .cancellation import Cancelled, cancel_scope
from .progress import Listener, progress_scope
from .tool_policy import Access, side_by_side

logger = logging.getLogger(__name__)

#: A coroutine function that runs one tool: ``(name, arguments) -> (text, is_error)``.
ToolFunction = Callable[[str, dict], Awaitable[Tuple[str, bool]]]

#: Tools that run at the same time.  Some start a KiCad of their own.
AT_ONCE = 4

_POLL_SECONDS = 0.1
#: Time a tool gets to finish by itself after Stop.
_GRACE_SECONDS = 1.0

STOPPED = "Stopped by the user."
STOPPED_WHILE_WRITING = (
    "Stopped by the user while the change was being made. It may still have been "
    "completed: read the file again before relying on its contents."
)


_Call = TypeVar("_Call")
_Result = TypeVar("_Result")


async def run_round(
    calls: Sequence[_Call], name_of: Callable[[_Call], str], run: Callable[[_Call], Awaitable[_Result]],
) -> List[_Result]:
    """Run the calls that a model made in one step, and return their results in the same order.

    Neighbours that only read run side by side.  Any other call waits for those
    before it, and those after it wait for it, so each finds what it would find
    if they ran one by one.
    """
    room = asyncio.Semaphore(AT_ONCE)

    async def run_when_free(call: _Call) -> _Result:
        async with room:
            return await run(call)

    results: List[_Result] = []
    for together, group in itertools.groupby(calls, key=lambda call: side_by_side(name_of(call))):
        if together:
            results += await asyncio.gather(*map(run_when_free, group))
        else:
            results += [await run(call) for call in group]
    return results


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
        progress: Optional[Listener] = None,
    ) -> Tuple[str, bool]:
        """Run a tool and return ``(text, is_error)``; returns early on *cancel*.

        *progress* gets what the tool says about its work, from its thread.
        """
        writes = access is not Access.READ
        started = threading.Event()

        def work() -> Tuple[str, bool]:
            if not writes:
                started.set()
                with cancel_scope(cancel), progress_scope(progress):
                    return asyncio.run(function(name, arguments))
            with self._write_lock:
                if cancel.is_set():
                    return STOPPED, True
                started.set()
                with cancel_scope(cancel), progress_scope(progress):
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
