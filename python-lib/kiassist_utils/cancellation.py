"""Cooperative cancellation for work running on a tool's worker thread.

The chat runs each tool on a worker thread and sets an event when the user
presses Stop.  Slow code deep inside a tool (a ``kicad-cli`` run, a download)
can look that event up here without every function in between having to pass
it along.  Outside a chat no event is set and the helpers do nothing.
"""

from __future__ import annotations

import contextlib
import threading
from contextvars import ContextVar
from typing import Iterator, Optional

_current: ContextVar[Optional[threading.Event]] = ContextVar(
    "kiassist_cancel_event", default=None
)


class Cancelled(Exception):
    """Raised by slow operations when the user asked them to stop."""


@contextlib.contextmanager
def cancel_scope(event: Optional[threading.Event]) -> Iterator[None]:
    """Make *event* the cancellation signal for code run inside the block."""
    token = _current.set(event)
    try:
        yield
    finally:
        _current.reset(token)


def current_event() -> Optional[threading.Event]:
    """Return what stops the surrounding call, to hand it to other threads."""
    return _current.get()


def is_cancelled() -> bool:
    """Return True when the surrounding tool call has been asked to stop."""
    event = current_event()
    return event is not None and event.is_set()
