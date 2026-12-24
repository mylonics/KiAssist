"""Which files make up a design, and copies of them to work on.

KiAssist never edits the user's files directly.  It works on a copy that
includes what is not saved yet when the design is open in KiCad.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Dict, Iterator, List, Mapping, Optional

from . import session
from .session import ENABLE_API_HINT, Editor, KiCadError, open_document

logger = logging.getLogger(__name__)

#: A file of the design by its path from the project folder, with "/".
Files = Dict[str, bytes]

_SHEET_FILE = re.compile(r'\(property\s+"Sheet ?file"\s+"((?:[^"\\]|\\.)*)"')
_FORMAT = re.compile(rb"\(version\s+(\d+)\)")


@dataclass(frozen=True)
class Design:
    """A schematic with all its sheets, or a board."""

    root: Path  #: the ``.kicad_sch`` or ``.kicad_pcb`` that KiCad opens
    project: Optional[Path] = None  #: the ``.kicad_pro``
    sheet_file: str = ""  #: the sheet the user named, from the project folder

    @property
    def folder(self) -> Path:
        return self.root.parent

    @property
    def is_board(self) -> bool:
        return self.root.suffix == ".kicad_pcb"

    def partner(self) -> "Design":
        """Return the schematic of this board, or the other way round."""
        root = self.root.with_suffix(".kicad_sch" if self.is_board else ".kicad_pcb")
        if not root.is_file():
            raise KiCadError(f"There is no {root.name} next to {self.root.name}.")
        return Design(root, self.project)


# --------------------------------------------------------------- finding


def _top_sheets(project: Path) -> List[str]:
    """Return the top-level sheets that *project* names, if it names any."""
    try:
        settings = json.loads(project.read_text(encoding="utf-8"))
        return [str(sheet["filename"]) for sheet in settings["schematic"]["top_level_sheets"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _root_of(project: Path) -> Path:
    root = project.with_suffix(".kicad_sch")
    sheets = _top_sheets(project)
    if len(sheets) > 1:
        raise KiCadError(
            f"{project.stem} has {len(sheets)} top-level sheets. KiAssist can only edit projects with one so far."
        )
    if not root.is_file():
        raise KiCadError(f"{project.stem} has no schematic {root.name}.")
    return root


def find_design(path: str | os.PathLike) -> Design:
    """Return the design that *path* belongs to.

    *path* can be a project, its folder, a board, or any sheet of a schematic.
    """
    path = Path(os.path.abspath(Path(path).expanduser()))
    if path.is_dir():
        projects = sorted(path.glob("*.kicad_pro"))
        if len(projects) != 1:
            names = ", ".join(project.name for project in projects)
            raise KiCadError(
                f"{path} has more than one project: {names}. Give the path of one." if projects
                else f"There is no KiCad project in {path}."
            )
        [path] = projects
    if path.suffix not in (".kicad_pro", ".kicad_sch", ".kicad_pcb"):
        raise KiCadError(f"{path.name} is not a KiCad schematic, board or project.")
    if not path.is_file():
        raise KiCadError(f"There is no file {path}.")
    if path.suffix == ".kicad_pro":
        return Design(_root_of(path), path)

    own = path.with_suffix(".kicad_pro")
    if path.suffix == ".kicad_pcb":
        return Design(path, own if own.is_file() else None)
    if own.is_file():
        return Design(_root_of(own), own)

    # A sheet further down: find the project that uses it.
    for folder in [path.parent, *path.parent.parents][:4]:
        for project in sorted(folder.glob("*.kicad_pro")):
            try:
                root = _root_of(project)
                sheets = read_saved(Design(root, project))
            except KiCadError:
                continue
            name = os.path.relpath(path, folder).replace(os.sep, "/")
            if name in sheets:
                return Design(root, project, name)
    return Design(path)


def _inside(design: Design, name: str) -> Path:
    """Return the path of a file of *design*, which must be in its folder."""
    folder = design.folder
    path = Path(os.path.normpath(folder / name))
    if "${" in name or not path.is_relative_to(folder):
        raise KiCadError(
            f"The sheet {name} is outside the project folder. KiAssist only edits files inside it."
        )
    return path


# --------------------------------------------------------------- reading


def read_saved(design: Design) -> Files:
    """Read every sheet of a schematic, or a board, from disk."""
    files: Files = {}
    waiting = [design.root.name]
    while waiting:
        name = waiting.pop()
        if name in files:
            continue
        path = _inside(design, name)
        try:
            files[name] = path.read_bytes()
        except OSError as exc:
            raise KiCadError(f"The file {name} could not be read: {exc.strerror or exc}.") from exc
        if design.is_board:
            break
        for found in _SHEET_FILE.findall(files[name].decode("utf-8", "replace")):
            sheet = re.sub(r"\\(.)", r"\1", found).replace("\\", "/")
            # Sheet files are named from the sheet they are on.
            near = _inside(design, str(PurePosixPath(name).parent / sheet))
            target = near if near.is_file() else _inside(design, sheet)
            waiting.append(target.relative_to(design.folder).as_posix())
    return files


def read_open(design: Design, editor: Editor) -> Files:
    """Read a design as it is in KiCad now, with changes that are not saved."""
    from kipy.errors import KiCadError as KipyError

    try:
        with open_document(editor.socket, design.root) as document:
            if design.is_board:
                return {design.root.name: document.get_as_string().encode("utf-8")}
            files: Files = {}
            for sheet in document.iter_sheets():
                # A sheet that was never saved has no file name yet.
                name = _inside(design, sheet.filename or design.root.name).relative_to(design.folder).as_posix()
                if name not in files:
                    files[name] = document.for_sheet(sheet).get_as_string().encode("utf-8")
            return files
    except KipyError as exc:
        raise KiCadError(f"KiCad could not hand over {design.root.name}: {exc}") from exc


def editor_of(design: Design) -> Optional[Editor]:
    """Return the KiCad that has *design* open, or ``None``.

    Raises:
        KiCadError: It is open, but that KiCad cannot be asked.
    """
    found = session.find_open(design.root)
    if found:
        return found[0]
    lock = session.lock_file(design.root)
    if not lock.exists():
        return None
    if any(editor.busy for editor in session.running_editors()):
        raise KiCadError("KiCad is waiting for a dialog. Close it, then try again.")
    raise KiCadError(
        f"{design.root.name} is open in KiCad, but KiCad does not answer KiAssist. {ENABLE_API_HINT} "
        f"If KiCad is not running, it left {lock.name} behind after a crash; delete that file."
    )


def read_current(design: Design) -> Files:
    """Read a design as the user sees it: open in KiCad, or from disk."""
    editor = editor_of(design)
    return read_open(design, editor) if editor else read_saved(design)


def fingerprint(path: str | os.PathLike) -> str:
    """Return a text that changes with the design at *path*, saved or not."""
    design = find_design(path)
    try:
        files = read_current(design)
    except KiCadError:  # open in a KiCad that does not answer
        files = read_saved(design)
    digest = hashlib.sha256()
    for name in sorted(files):
        digest.update(b"\0%s\0" % name.encode() + files[name])
    return digest.hexdigest()


class _Copies:
    """Copies of designs with changes that are not saved in KiCad."""

    _KEPT = 8

    def __init__(self) -> None:
        self._folder: Optional[tempfile.TemporaryDirectory] = None
        self._made: List[Path] = []
        self._lock = threading.Lock()

    def of(self, design: Design, files: Files) -> Path:
        digest = hashlib.sha256(str(design.root).encode())
        for name in sorted(files):
            digest.update(b"\0%s\0" % name.encode() + files[name])
        with self._lock:
            if self._folder is None:
                self._folder = tempfile.TemporaryDirectory(prefix="kiassist-open-", ignore_cleanup_errors=True)
            target = Path(self._folder.name).resolve() / digest.hexdigest()[:16]
            if target not in self._made:
                target.mkdir()
                write_copy(design, files, target)
                self._made.append(target)
                while len(self._made) > self._KEPT:
                    shutil.rmtree(self._made.pop(0), ignore_errors=True)
            return target


_copies = _Copies()


def current_file(path: str | os.PathLike) -> Path:
    """Return a file to read *path* from, as the user sees it.

    That is *path* itself, unless KiCad has it open with changes that are not
    saved.  Then it is a copy with those changes, for reading only.
    """
    path = Path(path)
    if path.suffix not in (".kicad_sch", ".kicad_pcb") or not session.editor_sockets():
        return path
    try:
        design = find_design(path)
        found = session.find_open(design.root)
        if not found or not found[1].modified:
            return path
        copy = _copies.of(design, read_open(design, found[0]))
        return copy / Path(os.path.abspath(path.expanduser())).relative_to(design.folder)
    except (KiCadError, OSError, ValueError) as exc:
        logger.warning("Reading the saved version of %s: %s", path, exc)
        return path


def current_board(path: str | os.PathLike) -> Path:
    """Like :func:`current_file` for a board, with its schematic next to it.

    The two can be open in KiCad with changes that are not saved.  Then both
    are copied, so that they can be compared as the user sees them.
    """
    path = Path(path)
    if not session.editor_sockets():
        return path
    try:
        board = find_design(path)
        designs = [board]
        if board.root.with_suffix(".kicad_sch").is_file():
            designs.append(board.partner())
        found = [session.find_open(design.root) for design in designs]
        if not any(one and one[1].modified for one in found):
            return path
        files: Files = {}
        for design, one in zip(designs, found):
            files.update(read_open(design, one[0]) if one else read_saved(design))
        return _copies.of(board, files) / board.root.name
    except (KiCadError, OSError, ValueError) as exc:
        logger.warning("Reading the saved version of %s: %s", path, exc)
        return path


# --------------------------------------------------------------- copying


def _settings_files(design: Design) -> Iterator[Path]:
    """Yield the files next to a design that KiCad reads along with it."""
    if design.project:
        yield design.project
        yield design.project.with_suffix(".kicad_dru")
    yield from (design.folder / name for name in ("sym-lib-table", "fp-lib-table"))
    yield from design.folder.glob("*.kicad_wks")


def write_copy(design: Design, files: Files, target: Path) -> Path:
    """Write *files* and the settings of *design* to *target*.

    Returns the path of the copy of the design's root file.
    """
    for source in _settings_files(design):
        try:
            content = source.read_bytes()
        except OSError:
            continue
        if source.name.endswith("lib-table"):
            # The project's own libraries stay where they are.
            folder = design.folder.as_posix().replace("\\", "\\\\").replace('"', '\\"')
            content = content.replace(b"${KIPRJMOD}", folder.encode("utf-8"))
        (target / source.name).write_bytes(content)
    for name, content in files.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return target / design.root.name


def format_version(content: bytes) -> int:
    """Return the file format number at the top of a KiCad file."""
    match = _FORMAT.search(content[:400])
    return int(match[1]) if match else 0


def replace_files(folder: Path, files: Mapping[str, Optional[bytes]], expected: Mapping[str, Optional[bytes]]) -> None:
    """Write *files* into *folder*, all of them or none.  One without content is deleted.

    Raises:
        KiCadError: A file is not what *expected* says it is, or is there although it says nothing about it.
    """
    def current(name: str) -> Optional[bytes]:
        try:
            return (folder / name).read_bytes()
        except FileNotFoundError:
            return None

    for name in files:
        if (there := current(name)) != expected.get(name):
            raise KiCadError(
                f"{name} was changed in the meantime." if expected.get(name) is not None or there is None
                else f"There is a file {name} by now, which KiAssist does not overwrite."
            )
    new: List[Any] = []
    done: List[str] = []
    try:
        for name, content in files.items():
            if content is None:
                continue
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            fresh = path.with_name(f".{path.name}.kiassist")
            fresh.write_bytes(content)
            if path.exists():
                os.chmod(fresh, path.stat().st_mode & 0o777)
            new.append((name, fresh))
        for name, fresh in new:
            os.replace(fresh, folder / name)
            done.append(name)
        for name in (name for name, content in files.items() if content is None):
            (folder / name).unlink(missing_ok=True)
            done.append(name)
    except OSError as exc:
        for name in done:
            if (old := expected.get(name)) is not None:
                (folder / name).write_bytes(old)
            else:
                (folder / name).unlink(missing_ok=True)
        raise KiCadError(f"The files could not be written, so nothing was changed: {exc}") from exc
    finally:
        for _, fresh in new:
            fresh.unlink(missing_ok=True)
