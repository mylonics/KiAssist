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
from kiassist_utils.kicad.geometry import symbol_pins
from kiassist_utils.kicad.session import KiCadError, windowless

#: KiCad loads every library for each draft, so only those that the tasks need.
SYMBOLS = (
    "Device", "power", "Amplifier_Operational", "Connector_Generic", "Diode", "LED", "Regulator_Linear",
    "Regulator_Switching", "Sensor_Temperature", "Transistor_FET",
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


def remove_loose_power(project: Path) -> List[Change]:
    """Return the change that removes power symbols with nothing on them."""
    with windowless(project.with_suffix(".kicad_sch")) as kicad:
        schematic = kicad.get_schematic()
        loose = {name for issue in run_checks(schematic, take_snapshot(schematic)) for name in issue.ids}
        names = [
            symbol.reference for symbol in schematic.get_symbols()
            if symbol.reference.startswith("#") and loose & {pin.id for pin in symbol_pins(symbol)}
        ]
    return [{"action": "remove", "references": names}]


def carry_out(project: Path, steps: Sequence[Step]) -> None:
    """Make and place the drafts in *steps*."""
    for step in steps:
        changes = [change for entry in step.changes for change in (entry(project) if callable(entry) else [entry])]
        drafts.place(drafts.make(str(project.with_suffix(step.suffix)), changes).id)


#: Every project has this name: a telling one would give the answer away.
_NAME = "design"


def make_project(folder: Path, steps: Sequence[Step]) -> Path:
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
    #: Contents of the design files, to see that nothing happened at all.
    files: Dict[str, bytes] = field(default_factory=dict, repr=False)


def read_state(project: Path) -> State:
    """Read the project as KiCad sees it, with the findings of ERC and DRC."""
    files = {
        file.name: file.read_bytes() for file in sorted(project.parent.iterdir())
        if file.suffix in (".kicad_sch", ".kicad_pcb")
    }
    with windowless(project.with_suffix(".kicad_sch")) as kicad:
        schematic = kicad.get_schematic()
        state = State(circuit_of(schematic), run_checks(schematic, take_snapshot(schematic)), files=files)
    file = project.with_suffix(".kicad_pcb")
    if b"(footprint" in files[file.name]:
        with windowless(file) as kicad:
            board = kicad.get_board()
            state.board = {item.reference_field.text.value: _placed(item) for item in board.get_footprints()}
            state.board_issues = run_checks(board, take_snapshot(board))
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

    def project(self, steps: Sequence[Step]) -> Path:
        """Return the project that *steps* make.  Work on a copy of it."""
        key = tuple(map(id, steps))
        if key not in self._made:
            if len(steps) == 1:
                self._made[key] = make_project(self.new_folder(), steps)
            else:
                self._made[key] = self.copy(self.project(steps[:-1]))
                carry_out(self._made[key], steps[-1:])
        return self._made[key]

    def state(self, steps: Sequence[Step]) -> State:
        project = self.project(steps)
        if project not in self._states:
            self._states[project] = read_state(project)
        return self._states[project]

    def copy(self, project: Path) -> Path:
        return copy_project(project, self.new_folder())

    def new_folder(self) -> Path:
        self._count += 1
        return self._folder / f"project{self._count}"
