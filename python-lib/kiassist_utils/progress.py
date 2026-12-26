"""Says what a slow tool is doing right now, for the step that the user sees.

A draft of a large design, a download or the router can take from seconds to
many minutes.  Code deep inside a tool calls :func:`say` without every function
in between having to pass something along, as with :mod:`.cancellation`.
Outside a chat nobody listens, and nothing happens.
"""

from __future__ import annotations

import contextlib
import logging
from contextvars import ContextVar
from typing import Callable, Iterator, Optional

logger = logging.getLogger(__name__)

Listener = Callable[[str], None]

_current: ContextVar[Optional[Listener]] = ContextVar("kiassist_progress", default=None)


@contextlib.contextmanager
def progress_scope(listener: Optional[Listener]) -> Iterator[None]:
    """Send what code inside the block says to *listener*."""
    token = _current.set(listener)
    try:
        yield
    finally:
        _current.reset(token)


def say(stage: str) -> None:
    """Tell the user what is done now, in a few words such as ``"Running ERC"``."""
    listener = _current.get()
    if listener is None:
        return
    try:
        listener(stage.strip().rstrip("\u2026"))
    except Exception:  # noqa: BLE001 - a tool must not fail because of what it says
        logger.exception("Could not show the progress")
