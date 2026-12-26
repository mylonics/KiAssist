"""KiCads without a window that stay for the next tool.

KiCad takes a quarter of a second to start and over a second more to load all
libraries, and nearly every tool needs one.  So a tool leaves its KiCad behind,
and the next one opens its design in it.  One is also started ahead when the
model begins to write a draft, which takes the model about as long.

Nothing gets from one design into the next: KiCad forgets what was not saved
when it closes a design, and reads the files, the settings and the libraries of
a project again when it opens one.  A KiCad in which a tool failed is not used
again.
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import sys
import threading
from concurrent.futures import Future
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

#: How long one waits for the next tool.
_WAITS_S = 90.0
#: How many wait, by whether they have the libraries.  Two versions of a design are compared side by side.
_MOST = {False: 2, True: 1}
#: With its libraries KiCad takes over a gigabyte.  Computers with less memory than this have a better use for it.
_LEAST_MEMORY = 12 * 1024**3
#: KiCad keeps a little memory of each design.
_MOST_USES = 50
#: Windows does not remove the folder of a design while a file in it is open, and
#: nobody tried yet whether KiCad really lets go of all of them there.
_STAY = sys.platform != "win32"
#: Longer than a KiCad ever takes to start.
_START_S = 60.0

_State = Tuple[str, int, int]


def _memory() -> int:
    """Return the size of the memory in bytes, 0 when the system does not say."""
    try:
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, ValueError, OSError):
        return 0


def _has_room() -> bool:
    return not 0 < _memory() < _LEAST_MEMORY


def _state_of(path: Path) -> _State:
    try:
        found = path.stat()
    except OSError:
        return str(path), 0, 0
    return str(path), found.st_mtime_ns, found.st_size


def _path_variables(settings: Path) -> str:
    """Return the variables for paths that the user set in KiCad, which writes the rest of the file often."""
    try:
        found = (json.loads(settings.read_text(encoding="utf-8")).get("environment") or {}).get("vars")
    except (OSError, ValueError, AttributeError):
        found = None
    return json.dumps(found or {})


@lru_cache(maxsize=2)
def _own_libraries(_tables: Tuple[Any, ...], share: Optional[Path]) -> Tuple[Path, ...]:
    """Return the libraries that did not come with KiCad.  They are the same while the tables are."""
    from ..kicad_parser.library import LibraryDiscovery

    libraries = LibraryDiscovery()
    paths = [entry.resolved_path() for entry in (*libraries.list_symbol_libraries(), *libraries.list_footprint_libraries())]
    return tuple(path for path in paths if path is not None and (share is None or share not in path.parents))


def library_state() -> List[Any]:
    """Return what tells whether KiCad's libraries are still those that were loaded.

    KiCad reads the libraries of a project when it opens one, but does not look
    again at the others.  Those KiCad comes with do not change by themselves.
    """
    from ..kicad_parser.library import _kicad_config_dir, _kicad_install_share_dir

    folder = _kicad_config_dir()
    tables = (
        _state_of(folder / "sym-lib-table"), _state_of(folder / "fp-lib-table"), _path_variables(folder / "kicad_common.json"),
    )
    state: List[Any] = list(tables)
    for path in _own_libraries(tables, _kicad_install_share_dir()):
        state.append(_state_of(path))
        if path.is_dir():
            state += [_state_of(file) for file in sorted(path.iterdir())]
    return state


def surroundings() -> Any:
    """Return which KiCad would be started now, and with which settings and libraries."""
    from .cli import MIN_API_VERSION, find_kicad_cli, settings_environment

    cli = find_kicad_cli(MIN_API_VERSION)
    settings = settings_environment(cli.version) if cli else {}
    return cli, settings, os.environ.get("KICAD_CONFIG_HOME"), library_state()


class Kept:
    """A KiCad that can stay for the next tool.  It may still be starting."""

    def __init__(self, libraries: bool) -> None:
        self.libraries = libraries
        self.uses = 0
        self._started_in: Any = None
        self._kicad: "Future[Any]" = Future()
        self._timer: Optional[threading.Timer] = None

    @property
    def kicad(self) -> Any:
        """The ``kipy.KiCad``, or the error that kept it from starting."""
        return self._kicad.result(_START_S)

    def start(self, libraries: str, path: str | os.PathLike = "") -> None:
        from .session import start_windowless

        try:
            self._started_in = surroundings()  # before they are loaded, so that no change is missed
            self._kicad.set_result(start_windowless(libraries, path))
        except Exception as exc:  # noqa: BLE001 - reported to the one who needs this KiCad
            self._kicad.set_exception(exc)

    def is_good(self) -> bool:
        """True when it runs and nothing changed that it would not notice."""
        try:
            return bool(self.kicad) and self._started_in == surroundings()
        except Exception as exc:  # noqa: BLE001 - the one who needs a KiCad then starts it and reports this
            logger.debug("KiCad did not start ahead: %s", exc)
            return False

    def wait(self, expired: Any) -> None:
        """Let it wait, and call *expired* when that takes too long."""
        self._timer = threading.Timer(_WAITS_S, expired, (self,))
        self._timer.daemon = True
        self._timer.start()

    def stop_waiting(self) -> None:
        if self._timer:
            self._timer.cancel()

    def close(self) -> None:
        self.stop_waiting()
        self._kicad.add_done_callback(lambda done: None if done.exception() else done.result().close())


def _close_designs(kicad: Any) -> bool:
    """Close what a tool had open, and say whether that worked."""
    from kipy.errors import ApiError, KiCadError as KipyError
    from kipy.proto.common.types import DocumentType

    try:
        for kind in (DocumentType.DOCTYPE_PCB, DocumentType.DOCTYPE_SCHEMATIC):
            try:
                found = kicad.get_open_documents(kind)
            except ApiError:
                continue  # it has none of that kind
            for document in found:
                kicad.close_document(document)
        return True
    except KipyError as exc:
        logger.debug("KiCad did not close a design: %s", exc)
        return False


class KeptKiCads:
    """The KiCads that wait, and those in use.  Safe to use from several threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiting: Dict[bool, List[Kept]] = {False: [], True: []}
        self._in_use: Set[Kept] = set()

    def prepare(self) -> None:
        """Start a KiCad with all libraries in the background, unless there is one."""
        if not _has_room():
            return
        with self._lock:
            if self._waiting[True] or any(one.libraries for one in self._in_use):
                return
            one = Kept(True)
            self._waiting[True].append(one)
            one.wait(self._expired)
        threading.Thread(target=one.start, args=("all",), name="kicad-ahead", daemon=True).start()

    def take(self, libraries: bool) -> Optional[Kept]:
        """Return a KiCad that waits, with or without all libraries, or ``None``.

        It belongs to the caller until :meth:`give_back` or :meth:`drop`.
        """
        while True:
            with self._lock:
                if not self._waiting[libraries]:
                    return None
                one = self._waiting[libraries].pop()
                self._in_use.add(one)
            one.stop_waiting()
            if one.is_good():
                return one
            self.drop(one, wait=False)

    def start(self, libraries: str = "", path: str | os.PathLike = "") -> Kept:
        """Start a KiCad with *path* open.  *libraries* is as for ``windowless``."""
        one = Kept(bool(libraries))
        with self._lock:
            self._in_use.add(one)
        try:
            # One that stays has to know them all, for whatever comes next.
            one.start("all" if libraries and self._may_stay(one) else libraries, path)
            one.kicad  # noqa: B018 - raises what went wrong
            return one
        except BaseException:
            self.drop(one)
            raise

    @staticmethod
    def _may_stay(one: Kept) -> bool:
        return _STAY and one.uses < _MOST_USES and (not one.libraries or _has_room())

    def give_back(self, one: Kept, wait: bool = True) -> None:
        """Keep a KiCad that worked as it should.  *wait* is as for :meth:`drop`."""
        one.uses += 1
        if self._may_stay(one) and _close_designs(one.kicad):
            with self._lock:
                self._in_use.discard(one)
                if len(self._waiting[one.libraries]) < _MOST[one.libraries]:
                    self._waiting[one.libraries].append(one)
                    one.wait(self._expired)
                    return
        self.drop(one, wait)

    def drop(self, one: Kept, wait: bool = True) -> None:
        """Stop a KiCad that is not needed any more, in the background unless *wait*."""
        with self._lock:
            self._in_use.discard(one)
        if wait:
            one.close()
        else:
            threading.Thread(target=one.close, name="kicad-close").start()

    def close(self) -> None:
        """Stop those that wait."""
        with self._lock:
            waiting = [one for kind in self._waiting.values() for one in kind]
            for kind in self._waiting.values():
                kind.clear()
        for one in waiting:
            one.close()

    def _expired(self, one: Kept) -> None:
        with self._lock:
            if one not in self._waiting[one.libraries]:
                return
            self._waiting[one.libraries].remove(one)
        one.close()


kept = KeptKiCads()
atexit.register(kept.close)
