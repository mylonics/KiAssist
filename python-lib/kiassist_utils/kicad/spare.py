"""A KiCad that is ready before a tool needs it.

A KiCad without a window takes over a second to start and to load all
libraries, and every draft needs a new one.  So one is started ahead when the
model begins to write a draft, which takes the model about as long, and waits
for a while.

It is used once.  What a draft does in it cannot reach the next one.
"""

from __future__ import annotations

import atexit
import logging
import os
import threading
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Callable, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: How long it waits.  With its libraries it takes over a gigabyte of memory.
_WAITS_S = 90.0
#: Computers with less memory have a better use for it.
_LEAST_MEMORY = 12 * 1024**3
#: Longer than a KiCad ever takes to start.
_START_S = 60.0


def _memory() -> int:
    """Return the size of the memory in bytes, 0 when the system does not say."""
    try:
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, ValueError, OSError):
        return 0


def _state_of(path: Path) -> Tuple[str, int, int]:
    try:
        found = path.stat()
    except OSError:
        return str(path), 0, 0
    return str(path), found.st_mtime_ns, found.st_size


def library_state() -> List[Tuple[str, int, int]]:
    """Return what tells whether KiCad's libraries are still those that were loaded.

    KiCad reads the libraries of a project when it opens one, but does not look
    again at the others.  Those KiCad comes with do not change by themselves.
    """
    from ..kicad_parser.library import LibraryDiscovery, _kicad_config_dir, _kicad_install_share_dir

    folder, share = _kicad_config_dir(), _kicad_install_share_dir()
    state = [_state_of(folder / name) for name in ("sym-lib-table", "fp-lib-table", "kicad_common.json")]
    libraries = LibraryDiscovery()
    for entry in (*libraries.list_symbol_libraries(), *libraries.list_footprint_libraries()):
        path = entry.resolved_path()
        if path is None or share is not None and share in path.parents:
            continue
        state.append(_state_of(path))
        if path.is_dir():
            state += [_state_of(file) for file in sorted(path.iterdir())]
    return state


class _Waiting:
    """A KiCad that starts in a thread of its own and is then ready."""

    def __init__(self, start: Callable[[], Any], expired: Callable[["_Waiting"], None]) -> None:
        self._kicad: "Future[Any]" = Future()
        self._timer = threading.Timer(_WAITS_S, expired, (self,))
        self._timer.daemon = True
        self._timer.start()
        self.state: Any = None
        threading.Thread(target=self._run, args=(start,), name="kicad-spare", daemon=True).start()

    def _run(self, start: Callable[[], Any]) -> None:
        try:
            self.state = library_state()  # before they are loaded, so that no change is missed
            self._kicad.set_result(start())
        except Exception as exc:  # noqa: BLE001 - the one who needs a KiCad then starts it and reports this
            self._kicad.set_exception(exc)

    def get(self) -> Optional[Any]:
        """Wait until it is ready and return it, or ``None`` when it cannot be used."""
        self._timer.cancel()
        try:
            kicad = self._kicad.result(_START_S)
        except Exception as exc:  # noqa: BLE001
            logger.debug("The spare KiCad did not start: %s", exc)
            return None
        if library_state() != self.state:
            kicad.close()
            return None
        return kicad

    def drop(self) -> None:
        self._timer.cancel()
        self._kicad.add_done_callback(lambda done: None if done.exception() else done.result().close())


class SpareKiCad:
    """Keeps at most one KiCad ready.  Safe to use from several threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiting: Optional[_Waiting] = None

    def prepare(self) -> None:
        """Start a KiCad in the background, unless one waits already."""
        from .session import start_windowless

        if 0 < _memory() < _LEAST_MEMORY:
            return
        with self._lock:
            if self._waiting is None:
                self._waiting = _Waiting(lambda: start_windowless("all"), self._expired)

    def take(self) -> Optional[Any]:
        """Return the KiCad that waits, which then belongs to the caller, or ``None``."""
        with self._lock:
            waiting, self._waiting = self._waiting, None
        return waiting.get() if waiting else None

    def close(self) -> None:
        """Stop the KiCad that waits."""
        with self._lock:
            waiting, self._waiting = self._waiting, None
        if waiting:
            waiting.drop()

    def _expired(self, waiting: _Waiting) -> None:
        with self._lock:
            if self._waiting is not waiting:
                return
            self._waiting = None
        waiting.drop()


spare = SpareKiCad()
atexit.register(spare.close)
