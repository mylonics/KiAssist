"""The files to order a board with.

:func:`make_package` makes nothing before everything that stands in the way of
an order is solved, or accepted by the user, and then checks what KiCad made.
"""

from __future__ import annotations

import contextlib
import csv
import hashlib
import json
import os
import re
import shutil
import uuid
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import date
from itertools import count
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

from ..progress import say
from . import session
from .bench import bench_plan, sides_of
from .boards import read_board
from .bom import Bom, bill_of_materials, listed, to_csv
from .circuit import Circuit, reference_key
from .cli import MIN_API_VERSION, find_kicad_cli, run_kicad_cli
from .design import Design, current_board
from .jlcpcb import checklist, place_parts, positions_csv
from .kinds import kind_of, poles
from .order_check import (
    Content, Gate, GateItem, Limits, board_of, check_content, check_for_order, copper_layers, layers_of, millimetres,
    number_of, read_content, same_parts,
)
from .session import KiCadError
from .versions import at_once

__all__ = ["Gate", "Limits", "NotReady", "Package", "PackageOptions", "check_for_order", "make_package"]

_TIMEOUT_S = 300


class NotReady(KiCadError):
    """The board cannot be ordered yet, see :attr:`gate`."""

    def __init__(self, gate: Gate, missing: Sequence[GateItem]) -> None:
        self.gate = gate
        reasons = "\n".join(f"- {item.message} [{item.id}]" for item in missing)
        super().__init__(
            f"No files were made, because {number_of(len(missing), 'thing')} must be solved first:\n{reasons}\n"
            "The user can also accept one of them, by its id and with a reason."
        )


@dataclass(frozen=True)
class PackageOptions:
    """What to make, and what the user accepts."""

    accepted: Mapping[str, str] = field(default_factory=dict)  #: reasons by the id of a blocker
    jlcpcb: bool = False  #: parts list and positions with the columns JLCPCB reads
    drawing: bool = True
    step: bool = True
    limits: Optional[Limits] = None
    bom: Optional[Bom] = None  #: a parts list with offers


@dataclass(frozen=True)
class PackageFile:
    name: str  #: from the folder of the package
    what: str
    bytes: int
    sha256: str


@dataclass(frozen=True)
class Package:
    """A folder with all files for an order."""

    folder: Path
    files: List[PackageFile]
    gate: Gate
    accepted: List[Dict[str, str]]  #: id, message and reason
    settings: List[str]  #: how the files were made
    notes: List[str]  #: what the user should know about them

    def to_dict(self) -> Dict[str, Any]:
        return {
            "folder": str(self.folder), "summary": f"The files to order {self.gate.board} are in {self.folder.name}.",
            "files": [{"name": file.name, "what": file.what, "bytes": file.bytes} for file in self.files],
            "accepted": self.accepted, "settings": self.settings, "notes": self.notes,
            "warnings": [item.message for item in self.gate.warnings], "not_checked": self.gate.not_checked,
        }


# --------------------------------------------------------------- the board


@dataclass
class _Work:
    """Where the files of a package are made."""

    cli: Path
    source: Path  #: the board, with changes that are not saved
    text: str
    folder: Path
    statistics: Dict[str, Any]
    circuit: Optional[Circuit] = None
    purposes: Dict[str, str] = field(default_factory=dict)  #: by the name of a file
    settings: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.source.stem

    def plot_setting(self, name: str) -> str:
        """Return one of the plot settings that are stored in the board."""
        match = re.search(rf"\({name} ([^)]*)\)", self.text)
        return {"true": "yes", "false": "no"}.get(match[1], match[1]) if match else ""

    @property
    def from_origin(self) -> bool:
        return self.plot_setting("useauxorigin") == "yes"

    def run(self, what: str, arguments: Sequence[str], output: Path) -> str:
        """Let KiCad make *output*, a file or files in a folder, and return what it says."""
        place = f"{output}{os.sep}" if output.is_dir() else str(output)
        command = ["pcb", "export", *arguments, "-o", place, str(self.source)]
        code, out, err = run_kicad_cli(self.cli, command, timeout=_TIMEOUT_S)
        if code or not output.exists():
            raise KiCadError(f"KiCad could not make the {what}: {(err or out).strip()[-300:] or f'exit code {code}'}")
        return f"{out}\n{err}"


#: What a board maker needs besides copper, with the function that a Gerber file names.
_MADE_LAYERS = {
    "F.Paste": "SolderPaste,Top", "B.Paste": "SolderPaste,Bot", "F.SilkS": "Legend,Top", "B.SilkS": "Legend,Bot",
    "F.Mask": "SolderMask,Top", "B.Mask": "SolderMask,Bot", "Edge.Cuts": "Profile",
}
#: Options of ``kicad-cli`` by the plot setting, and its value, that asks for them.
_PLOT_OPTIONS = {
    ("subtractmaskfromsilk", "yes"): ("--subtract-soldermask", "no silkscreen where the solder mask is open"),
    ("disableapertmacros", "yes"): ("--disable-aperture-macros", "no aperture macros"),
    ("usegerberattributes", "no"): ("--no-x2", "no X2 attributes"),
    ("usegerberadvancedattributes", "no"): ("--no-netlist", "no net names in the files"),
}


def _chosen_layers(work: _Work, layers: Mapping[int, str]) -> List[str]:
    """Return the further layers that the user ticked in KiCad's plot dialog."""
    try:
        chosen = int(work.plot_setting("layerselection").replace("_", ""), 16)
    except ValueError:
        return []
    return [
        name for number, name in layers.items()
        if chosen >> number & 1 and not name.endswith(".Cu") and name not in _MADE_LAYERS
    ]


def _make_gerbers(work: _Work) -> None:
    layers = layers_of(work.text)
    copper = copper_layers(layers)
    needed = [*copper, *(name for name in layers.values() if name in _MADE_LAYERS)]
    extra = _chosen_layers(work, layers)
    # KiCad's own option for the settings in the board would also take its
    # list of layers, which can lack one.  So the settings are passed one by one.
    chosen = [option for (name, value), option in _PLOT_OPTIONS.items() if work.plot_setting(name) == value]
    folder = work.folder / "gerbers"
    folder.mkdir()
    work.run("Gerber files", [
        "gerbers", "--check-zones", "-l", ",".join([*needed, *extra]), *(option for option, _ in chosen),
        *(["--use-drill-file-origin"] if work.from_origin else []),
    ], folder)
    work.run("drill files", [
        "drill", "--excellon-separate-th", *(["--drill-origin", "plot"] if work.from_origin else []),
    ], folder)
    origin = "drill and place origin" if work.from_origin else "corner of the sheet"
    work.settings += [
        f"Gerber files of all {len(copper)} copper layers, solder mask, solder paste, silkscreen and outline. "
        "Copper areas that were not up to date are filled again.",
        f"Positions count from the {origin}, as set in the board.",
        "Drill files in Excellon format, in mm, with plated and unplated holes apart.",
    ]
    if extra:
        work.settings.append(f"Also {', '.join(extra)}, which are ticked in the plot settings of the board.")
    if chosen:
        work.settings.append(f"From the plot settings of the board: {', '.join(meaning for _, meaning in chosen)}.")
    _check_gerbers(work, folder, copper, needed)
    _check_holes(work, folder)
    for path in folder.iterdir():
        work.purposes.setdefault(f"gerbers/{path.name}", "Further layer")


def _incomplete(problem: str) -> KiCadError:
    return KiCadError(f"The files that KiCad made are not complete, so they were not kept: {problem}")


def _check_gerbers(work: _Work, folder: Path, copper: Sequence[str], needed: Sequence[str]) -> None:
    """Check that the Gerber files have every layer and the size of the board."""
    contents = folder / f"{work.name}-job.gbrjob"
    try:
        job = json.loads(contents.read_text(encoding="utf-8"))
        made = {entry["FileFunction"]: folder / entry["Path"] for entry in job["FilesAttributes"]}
        size = job["GeneralSpecs"]["Size"]["X"], job["GeneralSpecs"]["Size"]["Y"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise _incomplete("the list of Gerber files is missing.") from exc
    work.purposes[f"gerbers/{contents.name}"] = "List of the layers"
    functions = dict(_MADE_LAYERS)
    for number, name in enumerate(copper, 1):
        functions[name] = f"Copper,L{number},{'Top' if number == 1 else 'Bot' if number == len(copper) else 'Inr'}"
    for name in needed:
        path = made.get(functions[name])
        text = path.read_text(encoding="utf-8", errors="replace") if path and path.is_file() else ""
        if not text.rstrip().endswith("M02*"):
            raise _incomplete(f"there is no Gerber file of {name}.")
        work.purposes[f"gerbers/{path.name}"] = f"Layer {name}"
        if name in copper and not re.search(r"D0?[13]\*", text):
            work.notes.append(f"There is no copper on {name}.")
    board = work.statistics["board"]
    expected = millimetres(board.get("width")), millimetres(board.get("height"))
    # The Gerber files count half a line on each side.
    if all(expected) and any(abs(a - b) > 1 for a, b in zip(size, expected)):
        there, here = (f"{one[0]:g} × {one[1]:g} mm" for one in (size, expected))
        raise _incomplete(f"the outline measures {there} in them, and {here} on the board.")


#: A hole, or both ends of a slot, in a drill file.
_HIT = re.compile(r"^X(-?[\d.]+)Y(-?[\d.]+)(?:G85X-?[\d.]+Y-?[\d.]+)?$", re.MULTILINE)


def _outline_box(text: str) -> Optional[Tuple[float, float, float, float]]:
    """Return left, bottom, right and top of the points in a Gerber file, in mm."""
    digits = re.search(r"%FSLAX\d(\d)Y\d\d\*%", text)
    points = re.findall(r"^X(-?\d+)Y(-?\d+)", text, re.MULTILINE)
    if not digits or not points or "%MOMM*%" not in text:
        return None
    xs, ys = ([int(point[axis]) / 10 ** int(digits[1]) for point in points] for axis in (0, 1))
    return min(xs), min(ys), max(xs), max(ys)


def _check_holes(work: _Work, folder: Path) -> None:
    """Check that the drill files have the holes of the board, inside its outline."""
    hits: List[Tuple[float, float]] = []
    for path in sorted(folder.glob("*.drl")):
        found = [(float(x), float(y)) for x, y in _HIT.findall(path.read_text(encoding="utf-8", errors="replace"))]
        if not found:
            path.unlink()  # board makers ask back about a file without holes
            continue
        work.purposes[f"gerbers/{path.name}"] = "Holes without copper" if "NPTH" in path.name else "Holes with copper"
        hits += found
    expected = sum(hole["count"] for hole in work.statistics.get("drill_holes") or [])
    if expected and not hits:
        raise _incomplete(f"the drill files are empty, and the board has {number_of(expected, 'hole')}.")
    if not hits:
        work.notes.append("The board has no holes, so there is no drill file.")
        return
    if len(hits) != expected:
        work.notes.append(
            f"KiCad counts {number_of(expected, 'hole')} on the board, and the drill files have {len(hits)}. "
            "Compare them before you order."
        )
    outside = _outside(hits, work, folder)
    if len(outside) == len(hits):
        raise _incomplete("the holes in the drill files are not on the board.")
    if outside:
        work.notes.append(f"{number_of(len(outside), 'hole')} outside the outline of the board.")


def _outside(hits: Sequence[Tuple[float, float]], work: _Work, folder: Path) -> List[Tuple[float, float]]:
    """Return the holes that are not inside the outline, as far as it is known."""
    path = next(iter(folder.glob("*-Edge_Cuts.*")), None)
    box = _outline_box(path.read_text(encoding="utf-8", errors="replace")) if path else None
    board = work.statistics["board"]
    if box is None or not board.get("has_outline"):
        return []
    # An arc reaches further than its ends, at most to the size of the board.
    spare = [
        max(millimetres(board.get(name)) - (box[axis + 2] - box[axis]), 0) + 0.1
        for axis, name in enumerate(("width", "height"))
    ]
    return [
        hit for hit in hits
        if any(not box[axis] - spare[axis] <= hit[axis] <= box[axis + 2] + spare[axis] for axis in (0, 1))
    ]


# --------------------------------------------------------------- assembly


def _make_positions(work: _Work, jlcpcb: bool, bom: Optional[Bom]) -> None:
    name = f"{work.name}_positions{'_jlcpcb' if jlcpcb else ''}.csv"
    path = work.folder / name
    work.run("position file", [
        "pos", "--format", "csv", "--units", "mm", "--side", "both", "--exclude-dnp",
        *(["--use-drill-file-origin"] if work.from_origin else []),
    ], path)
    with path.open(encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
    if jlcpcb:
        _place_for_jlcpcb(work, path, rows, bom)
    work.purposes[name] = "Where each part goes"
    placed = {row["Ref"] for row in rows}
    needed = [reference for line in bom.lines if line.on_board for reference in line.references] if bom else []
    if lost := [reference for reference in needed if reference not in placed]:
        work.notes.append(f"In the parts list, but not in the position file, so nobody places them: {listed(lost)}.")


def _place_for_jlcpcb(work: _Work, path: Path, rows: Sequence[Mapping[str, str]], bom: Optional[Bom]) -> None:
    """Write the positions as JLCPCB counts them, and what to look at in its preview."""
    numbers = {reference: line.lcsc_number for line in bom.lines for reference in line.references} if bom else {}
    parts = work.circuit.parts.values() if work.circuit else ()
    polarised = {part.reference for part in parts if kind_of(part) in ("diode", "led") or poles(part)}
    placed = place_parts(rows, read_board(work.source), numbers, polarised)
    path.write_bytes(positions_csv(placed).encode("utf-8"))
    work.settings.append(
        "Positions as JLCPCB counts them: from the middle of the part, and turned by the angle between KiCad's "
        "footprint and JLCPCB's drawing of the part, where a rule for it is known."
    )
    if not (parts_with_direction := [one for one in placed if one.has_direction]):
        return
    name = f"{work.name}_check-placement.md"
    (work.folder / name).write_text(checklist(placed, work.name), encoding="utf-8")
    work.purposes[name] = "What to look at in JLCPCB's placement preview"
    unsure = [one.reference for one in parts_with_direction if one.rule is None or not one.rule.is_sure]
    said = f"Look at {number_of(len(parts_with_direction), 'part')} in JLCPCB's placement preview before you pay, see {name}."
    if unsure:
        said += f" Nobody confirmed the angle there yet for these: {listed(unsure)}."
    work.notes.append(said)


def _make_drawings(work: _Work) -> None:
    sides = [("front", "F.Fab", [])]
    if work.statistics.get("components", {}).get("total", {}).get("back"):
        sides.append(("back", "B.Fab", ["--mirror"]))
    for side, layer, mirror in sides:
        name = f"{work.name}_assembly-{side}.pdf"
        work.run("assembly drawing", [
            "pdf", "--mode-single", "-l", f"{layer},Edge.Cuts", "--scale", "0", "--ibt", "--cdnp", "--sp",
            "--no-property-popups", "--black-and-white", *mirror,
        ], work.folder / name)
        work.purposes[name] = f"Drawing of the {side} for assembly"


def _make_step(work: _Work) -> None:
    name = f"{work.name}.step"
    try:
        said = work.run("3D model", ["step", "--subst-models", "--no-dnp"], work.folder / name)
    except KiCadError as exc:  # a board can be ordered without it
        (work.folder / name).unlink(missing_ok=True)
        work.notes.append(f"There is no STEP file. {exc}")
        return
    work.purposes[name] = "3D model"
    if lost := sorted(set(re.findall(r"Could not add 3D model for (\S+?)\.?$", said, re.MULTILINE)), key=reference_key):
        work.notes.append(f"Without their 3D model in the STEP file: {listed(lost)}.")


def _make_parts_list(work: _Work, bom: Optional[Bom], jlcpcb: bool) -> None:
    if bom is None:
        work.notes.append("There is no parts list, because the schematic could not be read.")
        return
    name = f"{work.name}_bom{'_jlcpcb' if jlcpcb else ''}.csv"
    (work.folder / name).write_bytes(to_csv(bom, "jlcpcb" if jlcpcb else "general").encode("utf-8"))
    work.purposes[name] = "Parts to buy"


# --------------------------------------------------------------- the package


def _make_bench_plan(work: _Work) -> None:
    """Say how to test the boards when they arrive."""
    if work.circuit is None:
        return
    name = f"{work.name}_first-tests.md"
    text = bench_plan(work.circuit, sides_of(work.source)).markdown(work.name)
    (work.folder / name).write_text(text, encoding="utf-8")
    work.purposes[name] = "What to measure first when the boards arrive"


def _zip_gerbers(work: _Work) -> None:
    """Pack what a board maker gets into one file."""
    name = f"{work.name}_gerbers.zip"
    files = sorted((work.folder / "gerbers").iterdir())
    with zipfile.ZipFile(work.folder / name, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, path.name)
    with zipfile.ZipFile(work.folder / name) as archive:
        if archive.testzip() or sorted(archive.namelist()) != [path.name for path in files]:
            raise _incomplete("the zip file is damaged.")
    work.purposes[name] = "Gerber and drill files, to upload to the board maker"


def _file(folder: Path, name: str, what: str) -> PackageFile:
    content = (folder / name).read_bytes()
    return PackageFile(name, what, len(content), hashlib.sha256(content).hexdigest())


def _make_files(work: _Work, bom: Optional[Bom], options: PackageOptions) -> List[PackageFile]:
    jobs = [lambda: _make_gerbers(work), lambda: _make_positions(work, options.jlcpcb, bom)]
    if options.drawing:
        jobs.append(lambda: _make_drawings(work))
    if options.step:
        jobs.append(lambda: _make_step(work))
    at_once(*jobs)
    _make_parts_list(work, bom, options.jlcpcb)
    _make_bench_plan(work)
    _zip_gerbers(work)
    if options.jlcpcb:
        work.settings.append("Parts list and position file with the columns JLCPCB reads.")
    return [_file(work.folder, name, work.purposes[name]) for name in sorted(work.purposes)]


@contextlib.contextmanager
def _same_view_settings(board: Path) -> Iterator[None]:
    """Put back the file with KiCad's view settings, which ``kicad-cli`` writes next to a board."""
    path = board.with_suffix(".kicad_prl")
    before = path.read_bytes() if path.is_file() else None
    try:
        yield
    finally:
        if session.lock_file(board).exists():
            pass  # open in KiCad, which looks after the file itself
        elif before is None:
            path.unlink(missing_ok=True)
        elif path.read_bytes() != before:
            path.write_bytes(before)


def _revision(content: Content) -> str:
    """Return the revision in the title block of the board, or else of the schematic."""
    sheet = content.sheets.get(content.board.root.with_suffix(".kicad_sch").name, b"").decode("utf-8", "replace")
    variables = content.project().get("text_variables") or {}
    for text in (content.text, sheet):
        if found := re.search(r'\(rev\s+(?:"((?:[^"\\]|\\.)*)"|([^\s)]+))\)', text):
            written = re.sub(r"\\(.)", r"\1", found[1] or found[2] or "")
            if revision := re.sub(r"\$\{(\w+)\}", lambda name: str(variables.get(name[1], "")), written).strip():
                return revision
    return ""


def _safe(text: str) -> str:
    """Return *text* as a part of a file name."""
    return re.sub(r"[^\w.+-]+", "-", text).strip("-.")[:60]


def _target(board: Design, folder: str | os.PathLike | None) -> Path:
    project = board.folder.resolve()
    target = (project / Path(folder or "fabrication").expanduser()).resolve()
    if not target.is_relative_to(project):
        raise KiCadError("The files for an order go into the project folder. Name a folder inside it.")
    if target.exists() and not target.is_dir():
        raise KiCadError(f"{target.name} is a file. Name a folder for the files of the order.")
    return target


def _accepted(gate: Gate, reasons: Mapping[str, str]) -> List[Dict[str, str]]:
    """Return what the user accepts, or raise for what is left."""
    if missing := [item for item in gate.blockers if item.id not in reasons]:
        raise NotReady(gate, missing)
    accepted = [
        {"id": item.id, "message": item.message, "reason": str(reasons[item.id] or "").strip()}
        for item in gate.blockers
    ]
    for entry in accepted:
        if not entry["reason"]:
            raise KiCadError(f"Say why this can be accepted: {entry['message']} [{entry['id']}]")
    return accepted


def _source(board: Design) -> Path:
    """Return a file of *board* as the user sees it."""
    source = current_board(board.root)
    found = session.find_open(board.root)
    if source == board.root and found and found[1].modified:
        raise KiCadError("KiCad did not hand over the changes that are not saved. Save the board, then try again.")
    return source


def _move(work: Path, target: Path, name: str) -> Path:
    """Give the finished folder its name, or one with a number when that is taken."""
    for number in count(1):
        folder = target / (name if number == 1 else f"{name}_{number}")
        if not folder.exists():
            work.rename(folder)
            return folder
    raise AssertionError("count() has no end")


def make_package(
    path: str | os.PathLike, target_folder: str | os.PathLike | None = None, options: Optional[PackageOptions] = None,
) -> Package:
    """Make all files to order the board of the project at *path*.

    They go into a folder of their own, named after the project, its revision
    and the date.  An earlier folder is never changed, and neither is the
    design.  Changes that are not saved in an open KiCad are included.

    Args:
        target_folder: Where that folder goes, inside the project.  Without
                       it, ``fabrication``.

    Raises:
        NotReady:   Something stands in the way that is not in ``options.accepted``.
        KiCadError: The files could not be made, or are not complete.
    """
    options = options or PackageOptions()
    board = board_of(path)
    target = _target(board, target_folder)
    content = read_content(board)
    gate, found = check_content(content, options.limits, options.bom)
    accepted = _accepted(gate, options.accepted)
    cli = find_kicad_cli(MIN_API_VERSION)
    if cli is None:
        raise KiCadError("KiAssist needs KiCad 11 or newer to make these files, and it was not found.")
    bom = bill_of_materials(found.circuit) if found.circuit is not None else None
    if bom and options.bom and same_parts(options.bom, bom):
        bom = options.bom

    source = _source(board)
    had_target = target.exists()
    folder = target / f".kiassist-{uuid.uuid4().hex[:8]}"
    try:
        folder.mkdir(parents=True)
        work = _Work(cli.path, source, content.text, folder, found.statistics, found.circuit)
        say("Making the files")
        with _same_view_settings(source):
            files = _make_files(work, bom, options)
        if source != board.root and "${VCS" in content.text:
            work.notes.append("The board shows its git commit. That text is empty, because there are unsaved changes.")
        if read_content(board).digest != gate.design:
            raise KiCadError("The design was changed while the files were made, so they were not kept. Try again.")
        revision = _revision(content)
        manifest = {
            "made_by": "KiAssist", "project": work.name, "revision": revision, "made": gate.checked,
            "kicad": gate.kicad, "design": {"sha256": gate.design, "files": content.hashes()},
            "files": [asdict(file) for file in files], "settings": work.settings, "notes": work.notes,
            "check": gate.to_dict(), "accepted": accepted,
        }
        text = json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
        (folder / "manifest.json").write_text(text, encoding="utf-8")
        files.append(_file(folder, "manifest.json", "What was checked, accepted and made"))
        parts = (_safe(work.name) or "board", revision and f"rev-{_safe(revision)}", date.today().isoformat())
        made = _move(folder, target, "_".join(filter(None, parts)))
        return Package(made, files, gate, accepted, work.settings, work.notes)
    except OSError as exc:
        raise KiCadError(f"The files could not be written to {target.name}: {exc.strerror or exc}.") from exc
    finally:
        shutil.rmtree(folder, ignore_errors=True)  # only still there when something went wrong
        if not had_target:
            with contextlib.suppress(OSError):
                target.rmdir()  # fails when the package is in it
