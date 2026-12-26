"""The projects the assistant works on: made by a script, and read back to score.

Everything happens in a sandbox: folders of its own for KiAssist and KiCad, so
that neither the user's settings nor an open KiCad change a result.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Sequence, Tuple, Union

from kiassist_utils.kicad import session
from kiassist_utils.kicad.changeset import take_snapshot
from kiassist_utils.kicad.checks import Issue, run_checks
from kiassist_utils.kicad.circuit import Circuit, circuit_of
from kiassist_utils.kicad.cli import MIN_API_VERSION, find_kicad_cli
from kiassist_utils.kicad.drafts import drafts
from kiassist_utils.kicad.editor import create_project
from kiassist_utils.kicad.session import KiCadError, windowless

#: KiCad loads every library for each draft, so only those that the tasks need.
SYMBOLS = (
    "Device", "power", "Amplifier_Operational", "Connector_Generic", "Diode", "LED",
    "MCU_Microchip_ATtiny", "Regulator_Linear", "Regulator_Switching", "Sensor_Temperature", "Transistor_FET",
)
FOOTPRINTS = (
    "Capacitor_SMD", "Connector_PinHeader_2.54mm", "Diode_SMD", "LED_SMD", "MountingHole", "Package_SO",
    "Package_TO_SOT_SMD", "Resistor_SMD",
)

Change = Dict[str, Any]


# --------------------------------------------------------------- sandbox


@contextmanager
def sandbox() -> Iterator[Path]:
    """Give KiAssist and KiCad empty settings, and yield a folder for projects."""
    kicad = find_kicad_cli(MIN_API_VERSION)
    if kicad is None:
        raise KiCadError("The tasks need KiCad 11 or newer, and it was not found.")
    with tempfile.TemporaryDirectory(prefix="kiassist-evals-", ignore_cleanup_errors=True) as name:
        folder = Path(name).resolve()
        settings = folder / "kicad-settings"
        _write_library_tables(kicad.path, settings / ".".join(str(part) for part in kicad.version[:2]))
        for new in ("home", "projects"):
            (folder / new).mkdir()
        wanted = {"KIASSIST_HOME": str(folder / "home"), "KICAD_CONFIG_HOME": str(settings)}
        before = {variable: os.environ.get(variable) for variable in wanted}
        open_editors = session.editor_sockets
        os.environ.update(wanted)
        session.editor_sockets = lambda: []  # what the user has open is none of the assistant's business here
        try:
            yield folder / "projects"
        finally:
            session.editor_sockets = open_editors
            for variable, value in before.items():
                if value is None:
                    os.environ.pop(variable, None)
                else:
                    os.environ[variable] = value


def _write_library_tables(cli: Path, folder: Path) -> None:
    share = next(
        (place for place in (cli.parents[1] / "SharedSupport", cli.parents[1] / "share" / "kicad")
         if (place / "symbols").is_dir()), None,
    )
    if share is None:
        raise KiCadError("KiCad's own libraries are not installed, and the tasks use parts from them.")
    folder.mkdir(parents=True)
    (folder / "kicad_common.json").write_text("{}", encoding="utf-8")  # KiCad was opened before
    for file, tag, kind, suffix, names in (
        ("sym-lib-table", "sym_lib_table", "symbols", ".kicad_sym", SYMBOLS),
        ("fp-lib-table", "fp_lib_table", "footprints", ".pretty", FOOTPRINTS),
    ):
        rows = "\n  ".join(
            f'(lib (name "{name}") (type "KiCad") (uri "{(share / kind / (name + suffix)).as_posix()}") '
            '(options "") (descr ""))' for name in names
        )
        (folder / file).write_text(f"({tag} (version 7)\n  {rows}\n)\n", encoding="utf-8")


# -------------------------------------------------------------- projects


@dataclass(frozen=True)
class Step:
    """One draft: changes to the schematic or the board, as ``kicad_draft`` takes them.

    An entry can also be a function that looks at the project and returns
    changes, for what is only known then.
    """

    suffix: str
    changes: Tuple[Union[Change, Callable[[Path], List[Change]]], ...]


def sch(*changes: Union[Change, Callable[[Path], List[Change]]]) -> Step:
    return Step(".kicad_sch", changes)


def pcb(*changes: Change) -> Step:
    return Step(".kicad_pcb", changes)


@dataclass(frozen=True)
class Paper:
    """A PDF in the folder of the project.  Each page is its lines, and ``|`` starts the next column."""

    name: str
    pages: Tuple[Tuple[str, ...], ...]


@dataclass(frozen=True)
class TextFile:
    """A file in the folder of the project, such as a library or a piece of firmware."""

    name: str
    text: str


@dataclass(frozen=True)
class JustDrawn:
    """Parts as KiCad calls them until they get a number: ``R?`` instead of ``R2``."""

    references: Tuple[str, ...]


@dataclass(frozen=True)
class ByHand:
    """A change to the file of the first sheet, or of the board, for what KiAssist has no action for but people do in KiCad."""

    edit: Callable[[str], str]
    suffix: str = ".kicad_sch"


#: What makes a project: drafts, files beside them, and what only somebody in KiCad would do.
Making = Union[Step, Paper, TextFile, JustDrawn, ByHand]


def _write_paper(file: Path, pages: Sequence[Sequence[str]]) -> None:
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Count {len(pages)} /Kids [{' '.join(f'{4 + 2 * n} 0 R' for n in range(len(pages)))}] >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    for number, lines in enumerate(pages):
        text = "".join(
            f"BT /F1 {10 if row else 18} Tf {60 + 130 * column} {780 - 18 * row} Td "
            f"({cell.strip().translate({40: r'\(', 41: r'\)'})}) Tj ET\n"
            for row, line in enumerate(lines) for column, cell in enumerate(line.split("|"))
        )
        objects += [
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> "
            f"/Contents {5 + 2 * number} 0 R >>",
            f"<< /Length {len(text)} >>\nstream\n{text}endstream",
        ]
    out, places = "%PDF-1.4\n", []
    for number, content in enumerate(objects, 1):
        places.append(len(out))
        out += f"{number} 0 obj\n{content}\nendobj\n"
    table = "".join(f"{place:010} 00000 n \n" for place in places)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n{table}"
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{out.index('xref')}\n%%EOF\n"
    file.write_bytes(out.encode("cp1252"))


def carry_out(project: Path, steps: Sequence[Making]) -> None:
    """Make and place the drafts in *steps*, and write the files."""
    for step in steps:
        if isinstance(step, Paper):
            _write_paper(project.parent / step.name, step.pages)
            continue
        if isinstance(step, TextFile):
            file = project.parent / step.name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(step.text, encoding="utf-8")
            continue
        if isinstance(step, JustDrawn):
            schematic = project.with_suffix(".kicad_sch")
            text = schematic.read_text(encoding="utf-8")
            for reference in step.references:
                text = text.replace(f'"{reference}"', f'"{reference.rstrip("0123456789")}?"')
            schematic.write_text(text, encoding="utf-8")
            continue
        if isinstance(step, ByHand):
            file = project.with_suffix(step.suffix)
            file.write_text(step.edit(file.read_text(encoding="utf-8")), encoding="utf-8")
            continue
        changes = [change for entry in step.changes for change in (entry(project) if callable(entry) else [entry])]
        drafts.place(drafts.make(str(project.with_suffix(step.suffix)), changes).id)


#: Every project has this name: a telling one would give the answer away.
_NAME = "design"


def make_project(folder: Path, steps: Sequence[Making]) -> Path:
    """Create a project in *folder* from *steps* and return its project file."""
    project, _schematic, _board = create_project(folder, _NAME)
    settings = json.loads(project.read_text(encoding="utf-8"))
    # Power comes in through headers, which ERC cannot know.
    settings["erc"]["rule_severities"]["power_pin_not_driven"] = "ignore"
    project.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    carry_out(project, steps)
    return project


def copy_project(project: Path, folder: Path) -> Path:
    """Return the project file of a copy of *project* in *folder*, without KiAssist's data."""
    shutil.copytree(project.parent, folder, ignore=shutil.ignore_patterns(".kiassist", "*.kicad_prl", "~*"))
    return folder / project.name


def edit_meanwhile(project: Path, steps: Sequence[Making], folder: Path) -> None:
    """Carry out *steps* as if the user had done it: in a copy in *folder*, so that no draft of KiAssist's is left."""
    copy = copy_project(project, folder)
    carry_out(copy, steps)
    for file in copy.parent.glob("*.kicad_*"):
        shutil.copyfile(file, project.parent / file.name)


# --------------------------------------------------------------- reading


@dataclass(frozen=True)
class Placed:
    """A footprint on the board, lengths in millimetres."""

    footprint: str
    x: float
    y: float
    rotation: float
    front: bool
    #: Net and centre of each pad.
    pads: Dict[str, Tuple[str, float, float]]


@dataclass
class State:
    """A project at one moment."""

    circuit: Circuit
    schematic_issues: List[Issue]
    board: Dict[str, Placed] = field(default_factory=dict)
    board_issues: List[Issue] = field(default_factory=list)
    #: Net, width and length of each track in millimetres, sorted.
    tracks: List[Tuple[str, float, float]] = field(default_factory=list)
    #: Contents of the design files, to see that nothing happened at all.
    files: Dict[str, bytes] = field(default_factory=dict, repr=False)
    #: Contents of the project's own symbol libraries and footprints, by their path in its folder.
    libraries: Dict[str, str] = field(default_factory=dict, repr=False)


def read_state(project: Path) -> State:
    """Read the project as KiCad sees it, with the findings of ERC and DRC."""
    files = {
        file.name: file.read_bytes() for file in sorted(project.parent.iterdir())
        if file.suffix in (".kicad_sch", ".kicad_pcb")
    }
    with windowless(project.with_suffix(".kicad_sch")) as kicad:
        schematic = kicad.get_schematic()
        state = State(circuit_of(schematic), run_checks(schematic, take_snapshot(schematic)), files=files)
    state.libraries = {
        file.relative_to(project.parent).as_posix(): file.read_text(encoding="utf-8")
        for file in sorted(project.parent.rglob("*.kicad_*")) if file.suffix in (".kicad_sym", ".kicad_mod")
    }
    file = project.with_suffix(".kicad_pcb")
    if b"(footprint" in files[file.name]:
        # Without its libraries KiCad has a warning for each part, unless it checked a schematic with the same ones before.
        with windowless(file, libraries="footprint") as kicad:
            board = kicad.get_board()
            state.board = {item.reference_field.text.value: _placed(item) for item in board.get_footprints()}
            state.board_issues = run_checks(board, take_snapshot(board))
            state.tracks = sorted(
                (track.net.name, track.width / 1e6, round(track.length() / 1e6, 3)) for track in board.get_tracks()
            )
    return state


def _placed(footprint: Any) -> Placed:
    from kipy.board_types import BoardLayer

    return Placed(
        footprint=str(footprint.definition.id), x=footprint.position.x / 1e6, y=footprint.position.y / 1e6,
        rotation=footprint.orientation.degrees % 360, front=footprint.layer == BoardLayer.BL_F_Cu,
        pads={
            pad.number: (pad.net.name, pad.position.x / 1e6, pad.position.y / 1e6)
            for pad in footprint.definition.pads if pad.number
        },
    )


class Starts:
    """The start projects.  Each is made once, and tasks with the same first steps share them."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._made: Dict[Tuple[int, ...], Path] = {}
        self._states: Dict[Path, State] = {}
        self._count = 0

    def project(self, steps: Sequence[Making]) -> Path:
        """Return the project that *steps* make.  Work on a copy of it."""
        key = tuple(map(id, steps))
        if key not in self._made:
            if len(steps) < 2:  # none for an empty project
                self._made[key] = make_project(self.new_folder(), steps)
            else:
                self._made[key] = self.copy(self.project(steps[:-1]))
                carry_out(self._made[key], steps[-1:])
        return self._made[key]

    def state(self, steps: Sequence[Making]) -> State:
        project = self.project(steps)
        if project not in self._states:
            self._states[project] = read_state(project)
        return self._states[project]

    def copy(self, project: Path) -> Path:
        return copy_project(project, self.new_folder())

    def new_folder(self) -> Path:
        self._count += 1
        return self._folder / f"project{self._count}"
