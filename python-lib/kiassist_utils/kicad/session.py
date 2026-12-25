"""Connections to KiCad 11: the editors that are open, or KiCad without a window.

Both speak the same API, so everything above this module works on either.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import tempfile
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .cli import MIN_API_VERSION, find_kicad_cli, settings_environment

logger = logging.getLogger(__name__)

_SOCKET_NAME = re.compile(r"api(?:-\d+)?\.sock", re.IGNORECASE)

ENABLE_API_HINT = (
    "Turn on Preferences > Plugins > Enable KiCad API in KiCad, then try again."
)


class KiCadError(Exception):
    """Something the user or the model can act on.  The message says what."""


@dataclass(frozen=True)
class OpenDocument:
    """A design that is open in a KiCad editor."""

    kind: str  #: ``"schematic"`` or ``"board"``
    path: Path  #: the root ``.kicad_sch`` or the ``.kicad_pcb``
    modified: bool  #: has changes that are not saved
    sheet: str = ""  #: the sheet shown in the editor, for example ``/Power/``


@dataclass(frozen=True)
class Editor:
    """A running KiCad that answers on its API."""

    socket: str
    version: str = ""
    #: KiCad is up but answers nothing, usually because a dialog is open.
    busy: bool = False
    project_name: str = ""
    project_dir: str = ""
    documents: Tuple[OpenDocument, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        """The shape the project picker in the UI expects."""
        def path_of(kind: str, suffix: str) -> Tuple[str, bool]:
            for doc in self.documents:
                if doc.kind == kind:
                    return str(doc.path), True
            guess = Path(self.project_dir, self.project_name + suffix)
            return (str(guess) if self.project_name and guess.is_file() else ""), False

        schematic, schematic_open = path_of("schematic", ".kicad_sch")
        board, board_open = path_of("board", ".kicad_pcb")
        name = self.project_name or "No Project Open"
        return {
            "socket_path": self.socket,
            "project_name": name,
            "display_name": self.project_name or ("KiCad (waiting for a dialog)" if self.busy else "KiCad (No Project)"),
            "version": self.version,
            "project_path": self.project_dir,
            "pcb_path": board,
            "schematic_path": schematic,
            "pcb_open": board_open,
            "schematic_open": schematic_open,
            "busy": self.busy,
        }


# ---------------------------------------------------------------- editors


def _socket_dir() -> Path:
    if os.name == "nt":
        return Path(tempfile.gettempdir()) / "kicad"
    flatpak = Path.home() / ".var/app/org.kicad.KiCad/cache/tmp/kicad"
    return flatpak if sys.platform.startswith("linux") and flatpak.is_dir() else Path("/tmp/kicad")


def editor_sockets() -> List[str]:
    """Return the API address of every KiCad that may be running.

    A KiCad that crashed leaves its socket behind, so an address is no proof
    that anything answers on it.
    """
    folder = _socket_dir()
    try:
        if os.name == "nt":
            # Named pipes, listed with the folder as part of the name.
            prefix = str(folder).replace("\\", "/").lower().rstrip("/") + "/"
            names = [
                pipe.replace("\\", "/")[len(prefix):]
                for pipe in os.listdir(r"\\.\pipe")
                if pipe.replace("\\", "/").lower().startswith(prefix)
            ]
        else:
            names = [entry.name for entry in folder.iterdir()]
    except OSError:
        return []
    return [f"ipc://{folder / name}" for name in sorted(names) if _SOCKET_NAME.fullmatch(name)]


@contextmanager
def connect(socket: str, timeout_ms: int = 5_000) -> Iterator[Any]:
    """Yield a ``kipy.KiCad`` for the editor at *socket*."""
    from kipy import KiCad

    kicad = KiCad(socket_path=socket, client_name=f"kiassist-{os.getpid()}", timeout_ms=timeout_ms)
    try:
        yield kicad
    finally:
        kicad.close()


def in_plain_words(error: Exception) -> str:
    """Return an error of the connection to KiCad so that a user knows what to do."""
    from kipy.errors import ApiError
    from kipy.proto.common import ApiStatusCode

    if isinstance(error, ApiError) and error.code == ApiStatusCode.AS_BUSY:
        return (
            "KiCad is busy: a part hangs on its cursor, or a dialog is open. Finish that, or leave it with Esc, "
            "and try again."
        )
    return f"KiCad reported a problem: {getattr(error, 'raw_message', '') or error}"


def _document_path(document: Any, suffix: str) -> Path:
    name = getattr(document, "board_filename", "") if suffix == ".kicad_pcb" else ""
    return Path(document.project.path, name or document.project.name + suffix)


def _describe(kicad: Any, socket: str) -> Editor:
    from kipy.board import Board
    from kipy.errors import ApiError
    from kipy.proto.common import ApiStatusCode
    from kipy.proto.common.types import DocumentType
    from kipy.schematic import Schematic

    waiting = (ApiStatusCode.AS_NOT_READY, ApiStatusCode.AS_BUSY)
    try:
        version = str(kicad.get_version())
    except ApiError as exc:
        if exc.code in waiting:
            return Editor(socket, busy=True)
        raise

    name = folder = ""
    documents: List[OpenDocument] = []
    kinds = (
        ("schematic", DocumentType.DOCTYPE_SCHEMATIC, ".kicad_sch", Schematic),
        ("board", DocumentType.DOCTYPE_PCB, ".kicad_pcb", Board),
        ("project", DocumentType.DOCTYPE_PROJECT, "", None),
    )
    for kind, doc_type, suffix, wrapper in kinds:
        try:
            found = kicad.get_open_documents(doc_type)
        except ApiError as exc:
            if exc.code in waiting:
                return Editor(socket, version=version, busy=True)
            continue  # that editor is not open
        for document in found:
            name = name or document.project.name
            folder = folder or document.project.path
            if wrapper is None:
                continue
            try:
                modified = wrapper(kicad._client, document).is_document_modified()
            except ApiError:
                modified = False
            sheet = document.sheet_path.path_human_readable if kind == "schematic" else ""
            documents.append(OpenDocument(kind, _document_path(document, suffix), modified, sheet))
    # KiCad reports the folder with a trailing separator.
    folder = str(Path(folder)) if folder else ""
    return Editor(socket, version, False, name, folder, tuple(documents))


def running_editors(timeout_ms: int = 3_000) -> List[Editor]:
    """Return every KiCad that answers on its API."""
    from kipy.errors import KiCadError as KipyError

    editors: List[Editor] = []
    for socket in editor_sockets():
        try:
            with connect(socket, timeout_ms) as kicad:
                editors.append(_describe(kicad, socket))
        except KipyError as exc:
            logger.debug("No KiCad answers at %s: %s", socket, exc)
    return editors


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.samefile(b)
    except OSError:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def find_open(path: str | os.PathLike) -> Optional[Tuple[Editor, OpenDocument]]:
    """Return the editor that has the root schematic or board *path* open."""
    target = Path(path)
    for editor in running_editors():
        for document in editor.documents:
            if _same_file(document.path, target):
                return editor, document
    return None


def lock_file(path: str | os.PathLike) -> Path:
    """Return the file KiCad keeps next to a design while it is open."""
    path = Path(path)
    return path.with_name(f"~{path.name}.lck")


def has_project_open(project: Path) -> bool:
    """True when a KiCad that answers has *project* open, even without its schematic or board."""
    return any(
        editor.project_dir and editor.project_name == project.stem and _same_file(Path(editor.project_dir), project.parent)
        for editor in running_editors()
    )


@contextmanager
def open_document(socket: str, path: Path) -> Iterator[Any]:
    """Yield the ``kipy`` schematic or board for *path* in a running KiCad."""
    from kipy.board import Board
    from kipy.proto.common.types import DocumentType
    from kipy.schematic import Schematic

    board = path.suffix == ".kicad_pcb"
    doc_type = DocumentType.DOCTYPE_PCB if board else DocumentType.DOCTYPE_SCHEMATIC
    # Placing a large change can take KiCad a while.
    with connect(socket, timeout_ms=60_000) as kicad:
        for document in kicad.get_open_documents(doc_type):
            if _same_file(_document_path(document, path.suffix), path):
                yield (Board if board else Schematic)(kicad._client, document)
                return
    raise KiCadError(f"{path.name} is no longer open in KiCad.")


# ------------------------------------------------------- without a window


def libraries_ready() -> bool:
    """False when neither the user nor KiCad itself has a list of libraries."""
    from ..kicad_parser.library import _kicad_config_dir, stock_library_table

    name = "sym-lib-table"
    return (_kicad_config_dir() / name).is_file() or stock_library_table(name) is not None


_environment_lock = threading.Lock()


@contextmanager
def _environment(extra: Dict[str, str]) -> Iterator[None]:
    """Set environment variables while a process starts: ``kipy`` takes none."""
    if not extra:
        yield
        return
    with _environment_lock:
        before = {name: os.environ.get(name) for name in extra}
        os.environ.update(extra)
        try:
            yield
        finally:
            for name, value in before.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value


def start_windowless(libraries: str = "", path: str | os.PathLike = "") -> Any:
    """Start a KiCad without a window and return the ``kipy.KiCad``, which the caller has to close."""
    from kipy import KiCad
    from kipy.errors import KiCadError as KipyError

    cli = find_kicad_cli(MIN_API_VERSION)
    if cli is None:
        raise KiCadError("KiAssist needs KiCad 11 or newer to edit a design, and it was not found.")
    try:
        with _environment(settings_environment(cli.version)):
            kicad = KiCad(headless=True, kicad_cli_path=str(cli.path), file_path=str(path) or None, timeout_ms=60_000)
    except (KipyError, TimeoutError, OSError) as exc:
        raise KiCadError(f"KiCad could not open {Path(path).name or 'without a window'}: {exc}") from exc
    try:
        _load(kicad, libraries)
    except BaseException:
        kicad.close()
        raise
    return kicad


def _load(kicad: Any, libraries: str) -> None:
    from kipy.proto.common.types import LibraryType

    kinds = {"symbol": LibraryType.LT_SYMBOL, "footprint": LibraryType.LT_FOOTPRINT}
    for name, kind in kinds.items():
        if libraries in (name, "all"):
            kicad.load_all_libraries(kind)
            kicad.wait_for_libraries(kind, interval_ms=50)


def _from_spare(path: Path, libraries: str) -> Optional[Any]:
    """Open *path* in the KiCad that waits, if there is one."""
    from kipy.errors import KiCadError as KipyError
    from kipy.proto.common.types import DocumentType

    from .spare import spare

    if not libraries or (kicad := spare.take()) is None:
        return None
    is_board = path.suffix == ".kicad_pcb"
    try:
        kicad.open_document(str(path), DocumentType.DOCTYPE_PCB if is_board else DocumentType.DOCTYPE_SCHEMATIC)
        _load(kicad, libraries)  # those of the project
        return kicad
    except KipyError as exc:
        logger.debug("The spare KiCad did not open %s: %s", path.name, exc)
        kicad.close()
        return None


@contextmanager
def windowless(path: str | os.PathLike = "", *, libraries: str = "", scratch: bool = False) -> Iterator[Any]:
    """Open *path* in KiCad without a window and yield the ``kipy.KiCad``.

    Args:
        path:      Schematic or board to open, if any.
        libraries: ``"symbol"`` or ``"footprint"`` to be able to place parts of
                   that kind, or ``"all"``.  Without a window KiCad loads none by itself.
        scratch:   *path* is a copy that nobody looks at while KiCad closes, so
                   there is no need to wait for that.
    """
    kicad = _from_spare(Path(path), libraries) if path else None
    if kicad is None:
        kicad = start_windowless(libraries, path)
    try:
        yield kicad
    finally:
        # Windows does not remove files that are still open.
        if scratch and sys.platform != "win32":
            threading.Thread(target=kicad.close, name="kicad-close").start()
        else:
            kicad.close()
