"""What changed in a design since an earlier version of it.

The earlier version is what is saved, a git commit or another file.  Parts and
nets are compared by what they mean, so that moving a symbol is no change and
a net with a new name is one, not twenty.
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from ..cancellation import Cancelled, is_cancelled
from ..validation import CheckReport, full_report
from .changeset import sheet_key
from .circuit import Circuit, Part, circuit_of, reference_key
from .cli import MIN_API_VERSION, find_kicad_cli, run_kicad_cli
from .design import _SHEET_FILE, Design, Files, _inside, editor_of, find_design, read_open, read_saved, write_copy
from .geometry import MM, Box
from .pictures import Picture, _export, _picture
from .session import KiCadError, windowless

logger = logging.getLogger(__name__)

_GIT_TIMEOUT_S = 20
_KICAD_TIMEOUT_S = 120
#: Exit code of ``kicad-cli ... diff`` for files that differ.
_DIFFERENT = 5
_SHEET_DPI, _BOARD_DPI = 200, 400
_MAX_SHEETS = 3
#: References and issues named in one go.
_LISTED = 12


# --------------------------------------------------------------- git


@dataclass(frozen=True)
class Commit:
    """A version of the design in git."""

    id: str
    short: str
    date: str  #: when it was made, in ISO format
    subject: str

    def __str__(self) -> str:
        return f"commit {self.short} of {self.date[:10]} ({self.subject})"

    def to_dict(self) -> Dict[str, str]:
        return {"id": self.id, "short": self.short, "date": self.date, "subject": self.subject}


def _git_program() -> str:
    found = shutil.which("git")
    if found == "/usr/bin/git" and sys.platform == "darwin" and not any(
        Path(folder).exists() for folder in ("/Library/Developer/CommandLineTools", "/Applications/Xcode.app")
    ):
        found = None  # only a stand-in, which would open a dialog to install Apple's developer tools
    if not found:
        raise KiCadError("Earlier versions are read with git, and git is not installed on this computer.")
    return found


class Repository:
    """The git repository around a project.  It is only ever read."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._program = _git_program()
        try:
            self._git("rev-parse", "--show-prefix")
        except KiCadError as exc:
            if "not a git repository" in str(exc):
                raise KiCadError(
                    f"{folder.name} is not in a git repository, so there are no earlier versions to compare with. "
                    "It can still be compared with the saved file or with another file."
                ) from None
            raise

    def _git(self, *arguments: str) -> bytes:
        environment = {
            name: value for name, value in os.environ.items()
            # Set when KiAssist is started by git itself, for another repository.
            if name not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_PREFIX", "GIT_OBJECT_DIRECTORY")
        }
        # Never ask for a password, load anything from a server, or write.
        environment.update(GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1", GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
        command = [self._program, "--no-pager", "--literal-pathspecs", "-c", "core.fsmonitor=false", *arguments]
        try:
            done = subprocess.run(  # noqa: S603 - controlled argv, no shell
                command, cwd=self._folder, env=environment, stdin=subprocess.DEVNULL, capture_output=True,
                timeout=_GIT_TIMEOUT_S, check=False,
            )
        except subprocess.TimeoutExpired:
            raise KiCadError("git took too long to answer. Try again later.") from None
        except OSError as exc:
            raise KiCadError(f"git could not be started: {exc.strerror or exc}.") from exc
        if done.returncode:
            said = done.stderr.decode("utf-8", "replace").strip()[:400]
            raise KiCadError(f"git could not read the repository: {said}")
        return done.stdout

    def commit(self, name: str = "HEAD") -> Commit:
        """Return the commit called *name*: an id, a tag or a branch."""
        try:
            found = self._git("rev-parse", "--verify", "--quiet", "--end-of-options", f"{name}^{{commit}}")
        except KiCadError:
            if name == "HEAD":
                raise KiCadError("The git repository has no commit yet, so there is nothing to compare with.") from None
            raise KiCadError(f"There is no commit {name!r} in the git repository.") from None
        return self._log(found.decode().strip(), "-n", "1")[0]

    def commits(self, names: Iterable[str], limit: int) -> List[Commit]:
        """Return the latest commits that changed one of the files *names*."""
        self.commit()
        return self._log("HEAD", "-n", str(limit), "--", *(f"./{name}" for name in names))

    def _log(self, *arguments: str) -> List[Commit]:
        text = self._git("log", "--no-show-signature", "--no-color", "--format=%H%x1f%h%x1f%cI%x1f%s", *arguments)
        return [Commit(*line.split("\x1f", 3)) for line in text.decode("utf-8", "replace").splitlines() if line]

    def read(self, commit: Commit, name: str) -> Optional[bytes]:
        """Return the file *name*, from the project folder, as it was in *commit*."""
        place = f"{commit.id}:./{name}"
        try:
            self._git("cat-file", "-e", place)
        except KiCadError as exc:
            if "took too long" in str(exc):
                raise
            return None
        content = self._git("cat-file", "blob", place)
        if content.startswith(b"version https://git-lfs."):
            raise KiCadError(f"{name} is stored with Git LFS, and KiAssist cannot read earlier versions from there.")
        return content


def list_versions(path: str | os.PathLike, limit: int = 30) -> List[Commit]:
    """Return the commits that changed the design at *path*, the latest first.

    Raises:
        KiCadError: There is no git, no repository, or no commit in it.
    """
    pair = _Pair.of(path)
    repository = Repository(pair.folder)
    names = {name for design in pair.designs for name in read_saved(design)}
    return repository.commits(sorted(names), max(1, limit))


def _read_commit(repository: Repository, commit: Commit, design: Design) -> Optional[Files]:
    """Return the files of *design* as they were in *commit*, or ``None`` if it was not there."""
    root = repository.read(commit, design.root.name)
    if root is None:
        return None
    files, waiting = {design.root.name: root}, [] if design.is_board else [design.root.name]
    while waiting:
        name = waiting.pop()
        for found in _SHEET_FILE.findall(files[name].decode("utf-8", "replace")):
            sheet = re.sub(r"\\(.)", r"\1", found).replace("\\", "/")
            # Sheet files are named from the sheet they are on, in old projects from the top one.
            for near in (str(PurePosixPath(name).parent / sheet), sheet):
                known = _inside(design, near).relative_to(design.folder).as_posix()
                if known in files:
                    break
                if (content := repository.read(commit, known)) is not None:
                    files[known] = content
                    waiting.append(known)
                    break
            else:
                raise KiCadError(f"The sheet {sheet} is missing in {commit}, so that version cannot be read.")
    return files


# --------------------------------------------------------------- both versions


@dataclass(frozen=True)
class _Pair:
    """A schematic and the board that belongs to it, or one of them."""

    schematic: Optional[Design]
    board: Optional[Design]
    problem: str = ""  #: why the schematic cannot be read

    @staticmethod
    def of(path: str | os.PathLike) -> "_Pair":
        named = Path(path)
        problem, schematic = "", None
        if named.suffix == ".kicad_pcb":
            board: Optional[Design] = find_design(named)
            beside = board.root.with_suffix(".kicad_sch")
            if beside.is_file():
                try:
                    schematic = find_design(beside)
                except KiCadError as exc:
                    problem = f"The schematic was not compared. {exc}"
        else:
            schematic = find_design(named)
            beside = schematic.root.with_suffix(".kicad_pcb")
            board = Design(beside, schematic.project) if beside.is_file() else None
        return _Pair(schematic, board, problem)

    @property
    def designs(self) -> List[Design]:
        return [design for design in (self.schematic, self.board) if design]

    @property
    def folder(self) -> Path:
        return self.designs[0].folder


@dataclass
class _Version:
    """One of the two versions, written to a folder for KiCad to read."""

    name: str  #: for people, such as ``"commit 1a2b3c4 of 2026-12-23 (Add regulator)"``
    files: Dict[bool, Files] = field(default_factory=dict)  #: by whether it is the board
    settings: Files = field(default_factory=dict)  #: of the project at that time
    roots: Dict[bool, Path] = field(default_factory=dict)

    def write(self, designs: Iterable[Design], folder: Path) -> None:
        folder.mkdir()
        for design in designs:
            self.roots[design.is_board] = write_copy(design, self.files[design.is_board], folder)
        for name, content in self.settings.items():
            (folder / name).write_bytes(content)


def _now(pair: _Pair, notes: List[str]) -> _Version:
    """Return the design as the user sees it."""
    version, unsaved = _Version("the design as it is now"), False
    for design in pair.designs:
        try:
            editor = editor_of(design)
        except KiCadError as exc:
            notes.append(f"{exc} So changes to {design.root.name} that are not saved are missing here.")
            editor = None
        version.files[design.is_board] = read_open(design, editor) if editor else read_saved(design)
        unsaved = unsaved or any(
            document.modified for document in (editor.documents if editor else ())
            if document.path.suffix == design.root.suffix
        )
    if unsaved:
        version.name += ", with changes that are not saved"
    return version


def _saved(pair: _Pair) -> _Version:
    return _Version("the saved files", {design.is_board: read_saved(design) for design in pair.designs})


def _committed(pair: _Pair, name: str) -> _Version:
    repository = Repository(pair.folder)
    commit = repository.commit(name)
    version = _Version(str(commit))
    for design in pair.designs:
        if (files := _read_commit(repository, commit, design)) is not None:
            version.files[design.is_board] = files
        if design.project:
            for file in (design.project.name, design.project.with_suffix(".kicad_dru").name):
                if (content := repository.read(commit, file)) is not None:
                    version.settings[file] = content
    if not version.files:
        raise KiCadError(f"{' and '.join(design.root.name for design in pair.designs)} was not in {commit} yet.")
    return version


# --------------------------------------------------------------- parts and nets


def _names(references: Iterable[str]) -> str:
    found = sorted(dict.fromkeys(references), key=reference_key)
    more = len(found) - _LISTED
    return ", ".join(found[:_LISTED]) + (f" and {more} more" if more > 0 else "")


def _and(texts: Sequence[str]) -> str:
    return " and ".join(filter(None, [", ".join(texts[:-1]), *texts[-1:]]))


def _matched(before: Circuit, after: Circuit) -> Tuple[List[Tuple[Part, Part]], List[Part], List[Part]]:
    """Return the parts in both versions, then those only in the first and only in the second.

    KiCad's ids find a part that got another number.  A part that was
    deleted and drawn again is found by its number.
    """
    left = dict(before.parts)
    by_id = {(part.sheet, identity): part.reference for part in before.parts.values() for identity in part.ids}
    pairs: Dict[str, Part] = {}
    for part in after.parts.values():
        old = next((by_id[key] for identity in part.ids if (key := (part.sheet, identity)) in by_id), None)
        if old in left:
            pairs[part.reference] = left.pop(old)
    for reference in after.parts:
        if reference not in pairs and reference in left:
            pairs[reference] = left.pop(reference)
    return (
        [(pairs[reference], part) for reference, part in after.parts.items() if reference in pairs],
        list(left.values()), [part for reference, part in after.parts.items() if reference not in pairs],
    )


def _short_name(lib_id: str, other: str) -> str:
    """Leave out the library when the name alone tells the two apart."""
    short, short_other = lib_id.rpartition(":")[2], other.rpartition(":")[2]
    return (short if short != short_other else lib_id) or "none"


def _edits(old: Part, new: Part) -> List[str]:
    """Return what is different about a part, without its nets."""
    said = []
    if old.value != new.value:
        said.append(f"{old.value or 'no value'} → {new.value or 'no value'}")
    if old.footprint != new.footprint:
        was, now = _short_name(old.footprint, new.footprint), _short_name(new.footprint, old.footprint)
        said.append(f"footprint {was} → {now}")
    if old.lib_id != new.lib_id:
        said.append(f"symbol {_short_name(old.lib_id, new.lib_id)} → {_short_name(new.lib_id, old.lib_id)}")
    if old.dnp != new.dnp:
        said.append("not placed any more" if new.dnp else "placed now")
    if old.in_bom != new.in_bom:
        said.append("in the bill of materials now" if new.in_bom else "not in the bill of materials any more")
    if old.on_board != new.on_board:
        said.append("on the board now" if new.on_board else "not on the board any more")
    texts = [{**part.fields, "datasheet": part.datasheet} for part in (old, new)]
    for name in dict.fromkeys([*texts[0], *texts[1]]):
        was, now = (text.get(name, "").strip() for text in texts)
        if was != now:
            said.append(f"{name} {was[:60] or 'none'} → {now[:60] or 'none'}")
    return said


def _described(parts: List[Part], verb: str) -> List[str]:
    """Return a sentence for each kind of part that was added or removed."""
    kinds: Dict[Tuple[str, str], List[Part]] = defaultdict(list)
    for part in parts:
        kinds[part.value, part.footprint.rpartition(":")[2]].append(part)
    said = []
    for texts, same in kinds.items():
        about = list(filter(None, texts))
        if len(same) == 1 and 0 < len(nets := same[0].nets()) <= 3:
            about.append(f"on {_and(nets)}")
        said.append(f"{_names(part.reference for part in same)} {verb}{': ' + ', '.join(about) if about else ''}")
    return said


def circuit_changes(before: Circuit, after: Circuit) -> List[str]:
    """Return sentences on how the parts, values and nets changed."""
    pairs, removed, added = _matched(before, after)
    said = _described(added, "added") + _described(removed, "removed")
    renumbered = [f"{old.reference} → {new.reference}" for old, new in pairs if old.reference != new.reference]
    if renumbered:
        more = len(renumbered) - _LISTED
        said.append(f"Other part numbers: {', '.join(renumbered[:_LISTED])}{f' and {more} more' if more > 0 else ''}")
    same: Dict[str, List[str]] = defaultdict(list)
    for old, new in pairs:
        for edit in _edits(old, new):
            same[edit].append(new.reference)
    said += [f"{_names(references)}: {edit}" for edit, references in same.items()]
    return said + _net_changes(before, after, pairs)


def _automatic(net: str) -> bool:
    """Say if KiCad made up the name of a net."""
    return net.rpartition("/")[2].startswith("Net-(")


def _net_changes(before: Circuit, after: Circuit, pairs: List[Tuple[Part, Part]]) -> List[str]:
    pins: List[Tuple[str, str, str, str]] = []  # reference, number, net before, net after
    said = []
    for old, new in pairs:
        was, now = ({pin.number: pin.net for pin in part.pins} for part in (old, new))
        pins += [(new.reference, number, was[number], net) for number, net in now.items() if number in was]
        for numbers, verb in ((now.keys() - was.keys(), "new"), (was.keys() - now.keys(), "gone")):
            if numbers:
                pins_are = f"pins {_names(numbers)} are" if len(numbers) > 1 else f"pin {_names(numbers)} is"
                said.append(f"{new.reference}: {pins_are} {verb}")

    followers: Dict[str, Counter[str]] = defaultdict(Counter)
    for _, _, was, now in pins:
        if was and now:
            followers[was][now] += 1
    # What each net is called now: a net that is gone went where most of its pins are.
    called = {}
    for net, names in followers.items():
        most = max(names, key=lambda name: (names[name], name))
        # One pin that was alone on its net has moved, rather than its net.
        if net in names or most not in before.nets or len(before.nets[net]) > 1 and net not in after.nets:
            called[net] = net if net in names else most
    sources: Dict[str, List[str]] = defaultdict(list)
    for net, name in called.items():
        sources[name].append(net)
    for name, nets in sorted(sources.items()):
        if len(nets) > 1:
            said.append(f"{_and(sorted(nets))} are one net now{f', called {name}' if name not in nets else ''}")
        elif nets[0] != name and not (_automatic(nets[0]) and _automatic(name)):
            said.append(f"The net {nets[0]} is called {name} now")

    moves: Dict[Tuple[str, str], Dict[str, List[str]]] = defaultdict(lambda: defaultdict(list))
    for reference, number, was, now in pins:
        if now != called.get(was, was):
            moves[was, now][reference].append(number)
    for (was, now), found in moves.items():
        who = [f"{part} pin{'s' if len(numbers) > 1 else ''} {', '.join(numbers)}" for part, numbers in found.items()]
        whose = _and(who[:_LISTED]) + (f" and pins of {len(who) - _LISTED} more parts" if len(who) > _LISTED else "")
        if not was:
            said.append(f"{whose} connected to {now}")
        elif not now:
            said.append(f"{whose} disconnected from {was}")
        else:
            said.append(f"{whose} moved from {was} to {now}")
    return said


# --------------------------------------------------------------- KiCad's own comparison


def _cli_path() -> Path:
    cli = find_kicad_cli(MIN_API_VERSION)
    if cli is None:
        raise KiCadError("KiAssist needs KiCad 11 or newer to compare designs, and it was not found.")
    return cli.path


def _differences(before: Path, after: Path) -> List[Dict[str, Any]]:
    """Return the items KiCad finds different in two files of a kind."""
    kind = "pcb" if after.suffix == ".kicad_pcb" else "sch"
    arguments = [kind, "diff", "--format", "json", str(before), str(after)]
    code, out, err = run_kicad_cli(_cli_path(), arguments, timeout=_KICAD_TIMEOUT_S)
    if code not in (0, _DIFFERENT):
        raise KiCadError(f"KiCad could not compare {after.name}: {(err or out).strip()[-300:]}")
    try:
        return json.loads(out)["changes"] if code else []
    except (ValueError, KeyError, TypeError) as exc:
        raise KiCadError(f"KiCad's comparison of {after.name} could not be read.") from exc


def _properties(change: Dict[str, Any]) -> Dict[str, Tuple[Any, Any]]:
    return {
        entry["name"]: (entry["before"].get("v"), entry["after"].get("v")) for entry in change.get("properties") or []
    }


_KINDS = {"added": "added", "removed": "removed", "modified": "changed"}
#: Items of a board by the word for them.  Everything else is a drawing.
_BOARD_WORDS = {
    "PCB_TRACK": "track", "PCB_ARC": "track", "PCB_VIA": "via", "ZONE": "copper area", "TEARDROP": "", "PCB_GROUP": "",
}


def _outline_ids(board: Path) -> set[str]:
    text = board.read_text(encoding="utf-8", errors="replace")
    return set(re.findall(r'\(layer "?Edge\.Cuts"?\)\s*\((?:uuid|tstamp) "?([0-9a-fA-F-]+)', text))


def _outline_size(board: Path) -> str:
    """Return ``"18 × 15 mm"``, or ``""`` for a board without a closed outline."""
    with tempfile.TemporaryDirectory(prefix="kiassist-size-", ignore_cleanup_errors=True) as folder:
        file = Path(folder) / "stats.json"
        command = ["pcb", "export", "stats", "--format", "json", "--output", str(file), str(board)]
        run_kicad_cli(_cli_path(), command, timeout=60)
        try:
            found = json.loads(file.read_text(encoding="utf-8"))["board"]
            return f"{float(found['width'].split()[0]):g} × {float(found['height'].split()[0]):g} mm"
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return ""


def _footprint_change(change: Dict[str, Any]) -> str:
    """Return what is different about a footprint, to follow its reference."""
    values = _properties(change)
    said = []
    steps = [values.get(f"Position {axis}", (0, 0)) for axis in "XY"]
    if distance := sum(((now or 0) - (was or 0)) ** 2 for was, now in steps) ** 0.5:
        said.append(f"moved by {distance / MM:.3g} mm")
    if "Orientation" in values:
        said.append(f"turned to {values['Orientation'][1] or 0:g}°")
    if "Layer" in values:
        said.append("moved to the other side")
    fields = [
        f"{name} {was or 'none'} → {now or 'none'}" for name, (was, now) in values.items()
        if (was or now) and all(value is None or isinstance(value, str) for value in (was, now))
        and len(f"{was}{now}") < 80
    ][:3]
    if not said and not fields:
        return " refreshed from its symbol or library"
    text = f" {_and(said)}" if said else ""
    return f"{text}: {', '.join(fields)} on the board" if fields else text


def board_changes(before: Path, after: Path, changes: Sequence[Dict[str, Any]]) -> List[str]:
    """Return sentences on what is different on a board."""
    parts: Dict[str, List[str]] = defaultdict(list)
    counts: Dict[Tuple[str, str], Counter[str]] = defaultdict(Counter)
    edges = _outline_ids(before) | _outline_ids(after)
    outline = False
    for change in changes:
        kind, name = _KINDS[change["kind"]], change.get("refdes") or ""
        if change["typeName"] == "FOOTPRINT":
            whole = {"added": " added to the board", "removed": " removed from the board"}
            what = whole.get(kind) or _footprint_change(change)
            parts[what].append(name or "a part without a number")
        elif change["id"].rpartition("/")[2] in edges:
            outline = True
        elif word := _BOARD_WORDS.get(change["typeName"], "drawing or text"):
            counts[word, kind][name] += 1
    said = [f"{_names(names)}{what}" for what, names in parts.items()]
    for (word, kind), nets in counts.items():
        number = sum(nets.values())
        plural = {"drawing or text": "drawings or texts"}.get(word, f"{word}s")
        on = _and(sorted(filter(None, nets))[:6])
        said.append(f"{number} {word if number == 1 else plural} {kind}{f' ({on})' if on else ''}")
    if outline:
        was, now = _outline_size(before), _outline_size(after)
        sizes = f": {was or 'not closed'} → {now or 'not closed'}" if was != now else ", with the same size"
        said.append(f"The board outline changed{sizes}")
    return said


# --------------------------------------------------------------- pictures


@dataclass(frozen=True)
class PicturePair:
    """The same part of a sheet or board in both versions, with the changes marked."""

    title: str
    before: Optional[Picture]
    after: Optional[Picture]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title, "before": self.before.to_dict() if self.before else None,
            "after": self.after.to_dict() if self.after else None,
        }


@dataclass(frozen=True)
class _Sheet:
    name: str
    page: str


def _boxes(changes: Iterable[Dict[str, Any]], unit: int) -> List[Tuple[str, Box]]:
    """Return where *changes* are.  KiCad gives left, top, width and height in *unit* nanometres."""
    found = []
    for change in changes:
        x, y, width, height = (value * unit for value in change["bbox"])
        found.append((_KINDS[change["kind"]], Box(x, y, x + width, y + height).grown(MM // 2)))
    return found


def _only(picture: Picture, drawn: str) -> Picture:
    """Leave out the marks of items that only the other version has."""
    return replace(picture, marks=tuple(mark for mark in picture.marks if mark[0] in ("changed", drawn)))


def _sheet_pictures(
    before: Path, after: Path, sheets: Sequence[Dict[str, _Sheet]], changes: Sequence[Dict[str, Any]],
) -> List[PicturePair]:
    by_sheet: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for change in changes:
        by_sheet[change["id"].strip("/").rpartition("/")[0]].append(change)
    pairs = []
    for key in sorted(by_sheet, key=lambda key: -len(by_sheet[key]))[:_MAX_SHEETS]:
        marks = _boxes(by_sheet[key], 100)  # KiCad's schematics count in 100 nm

        def draw(root: Path, known: Dict[str, _Sheet], drawn: str) -> Optional[Picture]:
            if key not in known:
                return None
            png = _export(["sch", "export", "png", "--dpi", str(_SHEET_DPI), "--pages", known[key].page], root)
            return _only(_picture(known[key].name, png, _SHEET_DPI, marks, 15 * MM, (110 * MM, 70 * MM)), drawn)

        title = next((known[key].name for known in reversed(sheets) if key in known), key)
        pair = PicturePair(title, *at_once(
            lambda: draw(before, sheets[0], "removed"), lambda: draw(after, sheets[1], "added"),
        ))
        if pair.before or pair.after:
            pairs.append(pair)
    return pairs


def _board_pictures(before: Path, after: Path, changes: Sequence[Dict[str, Any]]) -> List[PicturePair]:
    marks = _boxes(changes, 1)

    def draw(board: Path, drawn: str) -> Picture:
        png = _export([
            "pcb", "export", "png", "--dpi", str(_BOARD_DPI), "--use-theme-background",
            "--layers", "B.Cu", "--common-layers", "F.Cu,F.Silkscreen,Edge.Cuts",
        ], board)
        return _only(_picture("Board, front", png, _BOARD_DPI, marks, 5 * MM, (40 * MM, 25 * MM)), drawn)

    return [PicturePair("Board, front", *at_once(lambda: draw(before, "removed"), lambda: draw(after, "added")))]


# --------------------------------------------------------------- comparing


@dataclass
class Comparison:
    """What changed between two versions of a design."""

    before: str  #: names of the two versions, for people
    after: str
    schematic: List[str] = field(default_factory=list)
    board: List[str] = field(default_factory=list)
    #: ERC and DRC issues that are only in the later version, and only in the earlier one.
    new_issues: List[str] = field(default_factory=list)
    solved_issues: List[str] = field(default_factory=list)
    pictures: List[PicturePair] = field(default_factory=list)
    #: What was not compared, and why.
    notes: List[str] = field(default_factory=list)

    @property
    def same(self) -> bool:
        return not (self.schematic or self.board)

    def to_dict(self, *, pictures: bool = False) -> Dict[str, Any]:
        found: Dict[str, Any] = {
            "before": self.before, "after": self.after, "same": self.same, "schematic": self.schematic,
            "board": self.board, "new_issues": self.new_issues, "solved_issues": self.solved_issues,
            "notes": self.notes,
        }
        if pictures:
            found["pictures"] = [pair.to_dict() for pair in self.pictures]
        return found


def compare(
    path: str | os.PathLike, against: str = "commit", *, checks: bool = True, pictures: bool = True,
) -> Comparison:
    """Say what changed in the design at *path*.  Its schematic and its board are both compared.

    Args:
        path:     A project, schematic, sheet or board.  Changes that are not saved in KiCad count as well.
        against:  ``"saved"``, ``"commit"`` for the last git commit, the id of a commit, or another KiCad file.
        checks:   Also say which ERC and DRC issues are new or solved.
        pictures: Also draw what changed, before and after.

    Raises:
        KiCadError: One of the versions cannot be read.
    """
    pair, against = _Pair.of(path), str(against).strip()
    result = Comparison("", "", notes=[pair.problem] if pair.problem else [])
    later = _now(pair, result.notes)
    earlier, theirs = _earlier(pair, against)
    result.before, result.after = earlier.name, later.name
    if against == "saved" and later.files == earlier.files:
        result.notes.append("There are no changes in KiCad that are not saved.")

    with tempfile.TemporaryDirectory(prefix="kiassist-compare-", ignore_cleanup_errors=True) as folder:
        shared = [design for design in pair.designs if design.is_board in earlier.files]
        if len(theirs) == len(pair.designs):  # otherwise one file was named, and only that counts
            result.notes += [
                f"{design.root.name} is not in {earlier.name}, so it was not compared."
                for design in pair.designs if design not in shared
            ]
        shared = [design for design in shared if later.files[design.is_board] != earlier.files[design.is_board]]
        later.write(shared, Path(folder).resolve() / "after")
        earlier.write([theirs[design.is_board] for design in shared], Path(folder).resolve() / "before")
        for design in shared:
            if is_cancelled():
                raise Cancelled("Stopped by the user.")
            work = _compare_boards if design.is_board else _compare_schematics
            work(result, earlier.roots[design.is_board], later.roots[design.is_board], checks, pictures)
    return result


def _earlier(pair: _Pair, against: str) -> Tuple[_Version, Dict[bool, Design]]:
    """Return the version to compare with, and which designs it is made of."""
    own = {design.is_board: design for design in pair.designs}
    if against == "saved":
        return _saved(pair), own
    if Path(against).suffix in (".kicad_pro", ".kicad_sch", ".kicad_pcb"):
        file = pair.folder / Path(against).expanduser()  # an absolute path stays as it is
        other = _Pair.of(file)
        # A file that is named stands for itself, a project for all of it.
        is_board = file.suffix == ".kicad_pcb"
        wanted = [design for design in other.designs if file.suffix == ".kicad_pro" or design.is_board == is_board]
        version = _Version(str(file), {design.is_board: read_saved(design) for design in wanted})
        if not version.files.keys() & own.keys():
            kind = "board" if is_board else "schematic"
            raise KiCadError(f"{file.name} is a {kind}, and this design has none to compare with it.")
        return version, {design.is_board: design for design in wanted}
    return _committed(pair, "HEAD" if against in ("", "commit") else against), own


def at_once(*jobs: Callable[[], Any]) -> List[Any]:
    """Run *jobs*, which mostly wait for KiCad, side by side and return their results."""
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="kicad") as pool:
        # With the context, a job knows when the user stops the tool that started it.
        return [job.result() for job in [pool.submit(contextvars.copy_context().run, job) for job in jobs]]


def _read_schematic(root: Path) -> Tuple[Circuit, Dict[str, _Sheet]]:
    with windowless(root) as kicad:
        schematic = kicad.get_schematic()
        return circuit_of(schematic), {
            sheet_key(sheet): _Sheet(sheet.path.path_human_readable or "/", sheet.page_number)
            for sheet in schematic.iter_sheets()
        }


def _compare_schematics(result: Comparison, before: Path, after: Path, checks: bool, pictures: bool) -> None:
    (old, old_sheets), (new, new_sheets), changes = at_once(
        lambda: _read_schematic(before), lambda: _read_schematic(after), lambda: _differences(before, after),
    )
    result.schematic = circuit_changes(old, new)
    if checks:
        _add_issues(result, "ERC", ["sch", "erc"], before, after)
    if changes and not result.schematic:
        number = len(changes)
        result.schematic = [f"Only the drawing changed ({number} item{'s' if number > 1 else ''}), no part and no net"]
    if pictures and changes:
        _add_pictures(result, lambda: _sheet_pictures(before, after, (old_sheets, new_sheets), changes))


def _compare_boards(result: Comparison, before: Path, after: Path, checks: bool, pictures: bool) -> None:
    changes = _differences(before, after)
    result.board = board_changes(before, after, changes)
    if checks and changes:
        # Copper areas that are out of date would look like errors.
        _add_issues(result, "DRC", ["pcb", "drc", "--refill-zones"], before, after)
    if pictures and changes:
        _add_pictures(result, lambda: _board_pictures(before, after, changes))


def _add_issues(result: Comparison, name: str, command: List[str], before: Path, after: Path) -> None:
    """Check both versions and say which issues only one of them has."""
    try:
        old, new = map(_by_key, at_once(lambda: full_report(command, before), lambda: full_report(command, after)))
    except OSError as exc:
        result.notes.append(f"{name} was not compared. {exc}")
        return
    for target, found, other in ((result.new_issues, new, old), (result.solved_issues, old, new)):
        texts = Counter(text for key, text in found.items() if key not in other)
        target += [f"{name} {text}{f' ({count} times)' if count > 1 else ''}" for text, count in texts.items()]


def _by_key(report: CheckReport) -> Dict[Any, str]:
    """Return the text of each issue by what it is about: a longer track with the same problem is the same issue."""
    return {
        (issue.code, issue.sheet, frozenset(issue.ids)): f"{issue.severity}: {issue}" for issue in report.violations
    }


def _add_pictures(result: Comparison, draw: Callable[[], List[PicturePair]]) -> None:
    try:
        result.pictures += draw()
    except (OSError, ValueError) as exc:
        logger.warning("No picture of the changes: %s", exc)
        result.notes.append("The changes could not be drawn.")
