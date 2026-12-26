"""Whether a board can be ordered.

:func:`check_for_order` runs all checks of KiCad, compares the board with what
its maker can make, and says what stands in the way, with the evidence, and
what was not checked.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from ..progress import say
from ..validation import CheckReport, Violation, full_report
from .bom import Bom, BomLine, bill_of_materials, listed
from .circuit import Circuit, circuit_of_files
from .cli import MIN_API_VERSION, find_kicad_cli, run_kicad_cli
from .design import Design, Files, _top_sheets, editor_of, find_design, read_current, read_open, read_saved, write_copy
from .kinds import kind_of
from .part_check import PartChecks
from .session import KiCadError
from .versions import at_once

BLOCKER, WARNING, OK = "blocker", "warning", "ok"

_TIMEOUT_S = 600
#: Places named for one thing.
_EVIDENCE = 12
#: How long KiCad's answers for an unchanged design are used again.
_KEPT_S = 900


# --------------------------------------------------------------- what a board maker can make


@dataclass(frozen=True)
class Limits:
    """The finest details a board maker can make, in mm."""

    name: str
    source: str
    date: str  #: when the source was read
    track: float
    gap: float
    hole: float
    bare_hole: float  #: a hole without copper in it
    slot: float  #: width of a slot with copper in it
    pad_ring: float  #: copper around the hole of a pad
    via_ring: float
    hole_gap: float
    edge: float  #: from copper to the edge of the board
    smallest: Tuple[float, float]
    largest: Tuple[float, float]


_JLCPCB = {"source": "https://jlcpcb.com/capabilities/pcb-capabilities", "date": "2026-12-23"}
#: By the number of copper layers, for 35 µm of copper.
STANDARD_LIMITS = {
    2: Limits(
        "JLCPCB's standard 2-layer boards", **_JLCPCB, track=0.1, gap=0.1, hole=0.15, bare_hole=0.5, slot=0.5,
        pad_ring=0.18, via_ring=0.05, hole_gap=0.2, edge=0.2, smallest=(3, 3), largest=(600, 1020),
    ),
    4: Limits(
        "JLCPCB's standard 4-layer boards", **_JLCPCB, track=0.09, gap=0.09, hole=0.15, bare_hole=0.5, slot=0.35,
        pad_ring=0.15, via_ring=0.05, hole_gap=0.2, edge=0.2, smallest=(3, 3), largest=(596, 1016),
    ),
}


@dataclass(frozen=True)
class _Rule:
    """A limit that KiCad's design rules check can test."""

    limit: str  #: the field of :class:`Limits`
    constraint: str  #: in the language of KiCad's rules
    says: str
    status: str = BLOCKER
    condition: str = ""


_RULES = (
    _Rule("track", "track_width", "Tracks thinner than"),
    _Rule("gap", "clearance", "Gaps between copper narrower than"),
    _Rule("hole", "hole_size", "Holes smaller than"),
    _Rule("pad_ring", "annular_width", "Pads with less copper around the hole than", condition="A.Type == 'Pad'"),
    _Rule("via_ring", "annular_width", "Vias with less copper around the hole than", condition="A.Type == 'Via'"),
    _Rule("hole_gap", "hole_to_hole", "Holes closer together than", WARNING),
    _Rule("edge", "edge_clearance", "Copper closer to the edge of the board than", WARNING),
)


def _rules_file(limits: Limits) -> str:
    rows = ["(version 1)"]
    for rule in _RULES:
        condition = f' (condition "{rule.condition}")' if rule.condition else ""
        constraint = f"(constraint {rule.constraint} (min {getattr(limits, rule.limit):g}mm))"
        rows.append(f'(rule "{rule.limit}"{condition} {constraint})')
    return "\n".join(rows) + "\n"


#: Without limits of its own, so that only the rules above count.
_PROJECT_FOR_LIMITS = {
    "meta": {"version": 3},
    "board": {"design_settings": {
        "rules": dict.fromkeys((
            "min_clearance", "min_connection", "min_copper_edge_clearance", "min_hole_clearance", "min_hole_to_hole",
            "min_microvia_diameter", "min_microvia_drill", "min_silk_clearance", "min_through_hole_diameter",
            "min_track_width", "min_via_annular_width", "min_via_diameter",
        ), 0.0),
        "rule_severities": dict.fromkeys((
            "annular_width", "clearance", "copper_edge_clearance", "drill_out_of_range", "hole_to_hole", "track_width",
        ), "error"),
    }},
    "net_settings": {"meta": {"version": 4}, "classes": [
        {"name": "Default", "clearance": 0.0, "track_width": 0.2, "via_diameter": 0.6, "via_drill": 0.3},
    ]},
}


# --------------------------------------------------------------- the answer


@dataclass(frozen=True)
class GateItem:
    """One thing that was checked."""

    id: str  #: changes with the evidence, so that only what the user saw can be accepted
    status: str  #: "blocker", "warning" or "ok"
    message: str
    evidence: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        shown = list(self.evidence[:_EVIDENCE])
        if more := len(self.evidence) - len(shown):
            shown.append(f"and {more} more")
        return {"id": self.id, "status": self.status, "message": self.message, "evidence": shown}


@dataclass(frozen=True)
class Gate:
    """Whether a board can be ordered."""

    board: str
    design: str  #: a hash of the design as it was checked
    items: List[GateItem]
    not_checked: List[str]
    limits: Limits
    kicad: str
    checked: str  #: when, in ISO format

    def _with(self, status: str) -> List[GateItem]:
        return [item for item in self.items if item.status == status]

    @property
    def blockers(self) -> List[GateItem]:
        return self._with(BLOCKER)

    @property
    def warnings(self) -> List[GateItem]:
        return self._with(WARNING)

    @property
    def ready(self) -> bool:
        return not self.blockers

    @property
    def summary(self) -> str:
        if self.ready:
            also = f", with {number_of(len(self.warnings), 'warning')} to look at" if self.warnings else ""
            return f"Nothing stands in the way of ordering {self.board}{also}."
        verb = "stands" if len(self.blockers) == 1 else "stand"
        return f"{number_of(len(self.blockers), 'thing')} {verb} in the way of ordering {self.board}."

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ready": self.ready, "summary": self.summary, "items": [item.to_dict() for item in self.items],
            "not_checked": self.not_checked, "design": self.design, "kicad": self.kicad, "checked": self.checked,
            "limits": {"name": self.limits.name, "source": self.limits.source, "date": self.limits.date},
        }


def number_of(amount: int, noun: str) -> str:
    return f"{amount} {noun}{'' if amount == 1 else 's'}"


def _item(name: str, status: str, message: str, evidence: Iterable[str] = (), ids: Iterable[str] = ()) -> GateItem:
    """Return an item whose id is made of its *name*, its evidence and the *ids* of what it is about."""
    evidence = tuple(evidence)
    digest = hashlib.sha256("\0".join([message, *sorted(evidence), *sorted(ids)]).encode()).hexdigest()[:8]
    return GateItem(f"{name}-{digest}", status, message, evidence)


def _about(name: str, status: str, message: str, violations: Sequence[Violation]) -> GateItem:
    return _item(name, status, message, map(str, violations), (id_ for one in violations for id_ in one.ids))


# --------------------------------------------------------------- the design


def board_of(path: str | os.PathLike) -> Design:
    """Return the board of the project, schematic or board at *path*."""
    path = Path(os.path.abspath(Path(path).expanduser()))
    board = path.with_suffix(".kicad_pcb")
    if path.suffix == ".kicad_pro" and board.is_file():
        path = board  # also for a project with several top-level sheets
    design = find_design(path)
    if design.is_board:
        return design
    if not design.root.with_suffix(".kicad_pcb").is_file():
        raise KiCadError(f"{design.root.stem} has no board yet, so there is nothing to order.")
    return design.partner()


@dataclass
class Content:
    """A board with its schematic, as the user sees them."""

    board: Design
    files: Files
    sheets: Files = field(default_factory=dict)  #: empty when the schematic cannot be checked
    settings: Files = field(default_factory=dict)
    problem: str = ""  #: why the schematic cannot be checked

    @property
    def text(self) -> str:
        return self.files[self.board.root.name].decode("utf-8", "replace")

    def hashes(self) -> Dict[str, str]:
        everything = {**self.files, **self.sheets, **self.settings}
        return {name: hashlib.sha256(everything[name]).hexdigest() for name in sorted(everything)}

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.hashes()).encode()).hexdigest()

    def project(self) -> Dict[str, Any]:
        """Return the settings of the project, empty when there are none."""
        try:
            found = json.loads(self.settings[self.board.root.with_suffix(".kicad_pro").name])
        except (KeyError, ValueError):
            return {}
        return found if isinstance(found, dict) else {}


def read_content(board: Design) -> Content:
    """Read *board* and its schematic, with changes that are not saved in KiCad."""
    content = Content(board, read_current(board))
    if board.project:
        for path in (board.project, board.project.with_suffix(".kicad_dru")):
            with contextlib.suppress(OSError):
                content.settings[path.name] = path.read_bytes()
    if not board.root.with_suffix(".kicad_sch").is_file():
        return content
    if board.project and (number := len(_top_sheets(board.project))) > 1:
        content.problem = f"the project has {number} top-level sheets, and KiAssist can only read one so far"
        return content
    schematic = board.partner()
    editor = editor_of(schematic)
    try:
        content.sheets = read_open(schematic, editor) if editor else read_saved(schematic)
    except KiCadError as exc:
        content.problem = str(exc).rstrip(".")
    return content


def layers_of(text: str) -> Dict[int, str]:
    """Return the layers of a board by the numbers its file uses."""
    table = re.search(r"\n\s*\(layers\s*(\(\d+\s.*?\))\s*\)\s*\(setup", text, re.DOTALL)
    found = re.findall(r'\((\d+)\s+"?([^\s")]+)"?', table[1]) if table else []
    return {int(number): name for number, name in found}


def copper_layers(layers: Mapping[int, str]) -> List[str]:
    return [name for name in layers.values() if name.endswith(".Cu")]


def millimetres(text: Any) -> float:
    """Return the number in a text such as "18.0000 mm"."""
    match = re.match(r"[\d.]+", str(text or ""))
    return float(match[0]) if match else 0.0


# --------------------------------------------------------------- what KiCad finds


@dataclass
class Found:
    """What KiCad says about a design."""

    limits: Limits
    kicad: str
    items: List[GateItem] = field(default_factory=list)
    not_checked: List[str] = field(default_factory=list)
    statistics: Dict[str, Any] = field(default_factory=dict)
    circuit: Optional[Circuit] = None
    time: float = field(default_factory=time.monotonic)


#: What KiCad leaves out unless the user asks for it.
_OFF_BY_DEFAULT = {
    "missing_courtyard", "track_not_centered_on_via", "tuning_profile_track_geometries", "footprint_filters_mismatch",
    "footprint_type_mismatch", "single_global_label", "four_way_junction", "simulation_model_issue", "footprint_filter",
    "npth_inside_courtyard", "pth_inside_courtyard",  # up to KiCad 10
}
#: Checks an order depends on, also when the user switched them off.
_ALWAYS_ON = ("unconnected_items", "invalid_outline", "shorting_items", "tracks_crossing")
#: Differences between board and schematic that make a board that does not work.
_WRONG_BOARD = {
    "net_conflict": "Pads that are on another net than in the schematic",
    "missing_footprint": "Parts of the schematic that are not on the board",
}


def _title(violation: Violation) -> str:
    return re.sub(r"\s*\(.*\)$", "", violation.message, flags=re.DOTALL).rstrip(".") or violation.code


def _violation_items(name: str, about: str, violations: Sequence[Violation]) -> List[GateItem]:
    """Return an item for each kind of error, and one for all warnings."""
    errors: Dict[str, List[Violation]] = defaultdict(list)
    for violation in violations:
        if violation.severity == "error":
            errors[violation.code].append(violation)
    items = []
    for code, found in errors.items():
        times = f" ({len(found)} times)" if len(found) > 1 else ""
        items.append(_about(f"{name}-{code}", BLOCKER, f"{about}: {_title(found[0])}{times}.", found))
    if not errors:
        items.append(_item(name, OK, f"{about}: no errors."))
    if warnings := [violation for violation in violations if violation.severity != "error"]:
        text = f"{about}: {number_of(len(warnings), 'warning')}."
        items.append(_about(f"{name}-warnings", WARNING, text, warnings))
    return items


def _unrouted_item(violations: Sequence[Violation]) -> GateItem:
    if not violations:
        return _item("unrouted", OK, "Every connection is routed.")
    what = "1 connection is" if len(violations) == 1 else f"{len(violations)} connections are"
    evidence = [" to ".join(violation.items) for violation in violations]
    return _item("unrouted", BLOCKER, f"{what} not routed.", evidence, (id_ for one in violations for id_ in one.ids))


def _parity_items(violations: Sequence[Violation]) -> List[GateItem]:
    """Compare the board with the schematic.  KiCad calls every difference a warning."""
    items = []
    for code, what in _WRONG_BOARD.items():
        if found := [violation for violation in violations if violation.code == code]:
            items.append(_about(f"schematic-{code}", BLOCKER, f"{what}: {len(found)}.", found))
    if others := [violation for violation in violations if violation.code not in _WRONG_BOARD]:
        text = f"Smaller differences between board and schematic: {len(others)}."
        items.append(_about("schematic-warnings", WARNING, text, others))
    return items or [_item("schematic", OK, "The board has the parts and nets of the schematic.")]


def _outline_item(statistics: Mapping[str, Any], report: CheckReport, limits: Limits) -> GateItem:
    faults = [str(violation) for violation in report.violations if violation.code == "invalid_outline"]
    board = statistics["board"]
    if faults or not board.get("has_outline"):
        text = "The outline of the board on Edge.Cuts is missing or not closed."
        return _item("outline", BLOCKER, text, faults or ["KiCad finds no closed outline."])
    size = millimetres(board["width"]), millimetres(board["height"])
    small, large = sorted(size)
    text = f"The board is {size[0]:g} × {size[1]:g} mm"
    if small < limits.smallest[0] or large < limits.smallest[1]:
        least = f"{limits.smallest[0]:g} × {limits.smallest[1]:g} mm"
        return _item("outline-size", BLOCKER, f"{text}. The smallest of {limits.name} are {least}.")
    if small > limits.largest[0] or large > limits.largest[1]:
        most = f"{limits.largest[0]:g} × {limits.largest[1]:g} mm"
        return _item("outline-size", BLOCKER, f"{text}. The largest of {limits.name} are {most}.")
    return _item("outline", OK, f"{text}, and its outline is closed.")


def _hole_items(statistics: Mapping[str, Any], limits: Limits) -> List[GateItem]:
    """Check what the design rules of KiCad cannot tell apart."""
    items = []
    bare, slots = [], []
    for hole in statistics.get("drill_holes") or []:
        x, y = sorted((millimetres(hole["x_size"]), millimetres(hole["y_size"])))
        if not hole["plated"] and x < limits.bare_hole:
            bare.append(f"{hole['count']} × {x:g} mm")
        elif hole["plated"] and x != y and x < limits.slot:
            slots.append(f"{hole['count']} × {x:g} × {y:g} mm")
    if bare:
        text = f"Holes without copper smaller than {limits.bare_hole:g} mm, the limit of {limits.name}."
        items.append(_item("limits-bare_hole", BLOCKER, text, bare))
    if slots:
        text = f"Slots with copper narrower than {limits.slot:g} mm, the limit of {limits.name}."
        items.append(_item("limits-slot", BLOCKER, text, slots))
    if hidden := sum(statistics["vias"].get(kind, 0) for kind in ("blind", "buried", "micro")):
        text = f"Vias that do not go through the whole board, which {limits.name} cannot have: {hidden}."
        items.append(_item("limits-vias", BLOCKER, text))
    return items


def _limit_items(statistics: Mapping[str, Any], report: CheckReport, limits: Limits) -> List[GateItem]:
    """Compare a board with what its maker can make."""
    broken: Dict[str, List[Violation]] = defaultdict(list)
    for violation in report.violations:
        if rule := re.search(r"rule '(\w+)' ", violation.message):
            # The names of these rules mean nothing to the user.
            broken[rule[1]].append(replace(violation, message=violation.message.replace(rule[0], "")))
    items = _hole_items(statistics, limits)
    for rule in _RULES:
        if found := broken[rule.limit]:
            limit = f"{getattr(limits, rule.limit):g} mm, the limit of {limits.name}"
            items.append(_about(f"limits-{rule.limit}", rule.status, f"{rule.says} {limit}: {len(found)}.", found))
    if any(item.status == BLOCKER for item in items):
        return items
    evidence = [f"No gap between copper narrower than {limits.gap:g} mm"]
    if track := millimetres(statistics["board"].get("min_track_width")):
        evidence.append(f"Thinnest track {track:g} mm, limit {limits.track:g} mm")
    if hole := millimetres(statistics["board"].get("min_drill_diameter")):
        evidence.append(f"Smallest hole {hole:g} mm, limit {limits.hole:g} mm")
    return [*items, _item("limits", OK, f"The board is within the limits of {limits.name}.", evidence)]


def _statistics(cli: Path, board: Path) -> Dict[str, Any]:
    report = board.with_suffix(".stats.json")
    command = ["pcb", "export", "stats", "--format", "json", "-o", str(report), str(board)]
    code, out, err = run_kicad_cli(cli, command, timeout=_TIMEOUT_S)
    try:
        found = json.loads(report.read_text(encoding="utf-8"))
        return {**found, "board": dict(found["board"]), "vias": dict(found["vias"])}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise KiCadError(f"KiCad could not measure the board ({code}): {(err or out).strip()[-300:]}") from exc


def _check_board(content: Content, folder: Path, found: Found, cli: Path) -> None:
    copy = folder / content.board.root.name
    if settings := content.project():
        rules = settings.setdefault("board", {}).setdefault("design_settings", {}).setdefault("rule_severities", {})
        rules.update(dict.fromkeys(_ALWAYS_ON, "error"))
        copy.with_suffix(".kicad_pro").write_text(json.dumps(settings), encoding="utf-8")
    parity = ["--schematic-parity"] if content.sheets else []
    report = full_report(["pcb", "drc", "--refill-zones", "--save-board", *parity], copy, timeout=_TIMEOUT_S)

    limited = folder / "limits" / copy.name
    limited.parent.mkdir()
    shutil.copyfile(copy, limited)
    limited.with_suffix(".kicad_pro").write_text(json.dumps(_PROJECT_FOR_LIMITS), encoding="utf-8")
    limited.with_suffix(".kicad_dru").write_text(_rules_file(found.limits), encoding="utf-8")
    against_limits, found.statistics = at_once(
        lambda: full_report(["pcb", "drc"], limited, timeout=_TIMEOUT_S), lambda: _statistics(cli, copy),
    )
    groups: Dict[str, List[Violation]] = defaultdict(list)
    for violation in report.violations:
        if violation.code != "invalid_outline":
            groups[violation.group].append(violation)
    found.items += [
        *_violation_items("drc", "Design rules check", groups["violations"]),
        _unrouted_item(groups["unconnected_items"]),
        *(_parity_items(groups["schematic_parity"]) if content.sheets else []),
        _outline_item(found.statistics, report, found.limits),
        *_limit_items(found.statistics, against_limits, found.limits),
    ]
    if not any(millimetres(found.statistics["board"].get(f"{side}_copper_area")) for side in ("front", "back")):
        found.items.append(_item("copper", WARNING, "There is no copper on the outside of the board."))
    excluded = content.project().get("board", {}).get("design_settings", {}).get("drc_exclusions")
    found.not_checked += _left_out(report, "design", excluded)


def _check_schematic(content: Content, folder: Path, found: Found) -> None:
    schematic = Design(content.board.root.with_suffix(".kicad_sch"), content.board.project)
    report, found.circuit = at_once(
        lambda: full_report(["sch", "erc"], folder / schematic.root.name, timeout=_TIMEOUT_S),
        lambda: circuit_of_files(schematic, content.sheets),
    )
    found.items += _violation_items("erc", "Electrical rules check", report.violations)
    found.not_checked += _left_out(report, "electrical", content.project().get("erc", {}).get("erc_exclusions"))


def _left_out(report: CheckReport, kind: str, excluded: Any) -> List[str]:
    """Say what the user has switched off."""
    said = []
    if off := sorted(text for code, text in report.ignored.items() if code not in _OFF_BY_DEFAULT):
        said.append(f"Checks that are switched off in the {kind} rules of the project: {listed(off, 8)}.")
    if excluded:
        said.append(f"{number_of(len(excluded), 'finding')} of the {kind} rules check that the user excluded in KiCad.")
    return said


def _beyond_the_limits(text: str, layers: int, limits: Limits) -> List[str]:
    """Say where the board is of another kind than the *limits* are for."""
    said = []
    if layers > 4:
        said.append(f"The limits for {layers} copper layers. The board was compared with {limits.name}.")
    copper = [float(found) for found in re.findall(r'\(type "copper"\)\s*\(thickness ([\d.]+)', text)]
    if max(copper, default=0) > 0.036:
        said.append(
            f"The limits for {max(copper) * 1000:g} µm of copper, which needs wider tracks and gaps. "
            "The board was compared with the limits for 35 µm."
        )
    return said


_answers: "OrderedDict[Tuple[Any, ...], Found]" = OrderedDict()
_answers_lock = threading.Lock()


def _ask_kicad(content: Content, limits: Optional[Limits]) -> Found:
    """Return what KiCad says, from memory when it was asked a moment ago."""
    key = (content.board.root, content.digest, limits)
    with _answers_lock:
        known = _answers.get(key)
    if known and time.monotonic() - known.time < _KEPT_S:
        return known
    cli = find_kicad_cli(MIN_API_VERSION)
    if cli is None:
        raise KiCadError("KiAssist needs KiCad 11 or newer to check a board, and it was not found.")
    layers = len(copper_layers(layers_of(content.text)))
    limits = limits or STANDARD_LIMITS[4 if layers > 2 else 2]
    found = Found(limits, cli.version_text, not_checked=_beyond_the_limits(content.text, layers, limits))
    with tempfile.TemporaryDirectory(prefix="kiassist-order-", ignore_cleanup_errors=True) as name:
        folder = Path(name).resolve()
        write_copy(content.board, {**content.files, **content.sheets}, folder)
        jobs = [lambda: _check_board(content, folder, found, cli.path)]
        if content.sheets:
            jobs.append(lambda: _check_schematic(content, folder, found))
        say("Running DRC and ERC" if content.sheets else "Running DRC")
        try:
            at_once(*jobs)
        except OSError as exc:
            raise KiCadError(f"The board could not be checked. {exc}") from exc
    if content.problem:
        found.items.append(_item("schematic", WARNING, f"The schematic was not checked: {content.problem}."))
    elif not content.sheets:
        found.not_checked.append("The schematic, because there is none next to the board.")
    with _answers_lock:
        _answers[key] = found
        while len(_answers) > 4:
            _answers.popitem(last=False)
    return found


# --------------------------------------------------------------- the parts


def same_parts(one: Bom, other: Bom) -> bool:
    """Return whether two parts lists are for the same parts of a design."""
    first, second = ({(line.mpn, line.lcsc, *line.references) for line in bom.lines} for bom in (one, other))
    return first == second


def _part_items(circuit: Circuit, offers: Optional[Bom]) -> Tuple[List[GateItem], List[str]]:
    """Check that all parts can be bought."""
    bom, not_checked = bill_of_materials(circuit), []
    if offers is None or not offers.has_offers:
        not_checked.append("Whether the parts are in stock, because prices and stock were not looked up.")
    elif same_parts(offers, bom):
        bom = offers
    else:
        not_checked.append("Whether the parts are in stock, because the prices are of another version of the design.")

    def about(line: BomLine) -> str:
        return f"{listed(line.references)} ({', '.join(filter(None, (line.value, line.package)))})"

    items = []
    if shared := [part for part in circuit.parts.values() if part.shared_by > 1]:
        text = "Several parts have the same reference, so there are too few in the parts list."
        items.append(_item("parts-reference", BLOCKER, text, [f"{part.reference}: {part.shared_by} parts" for part in shared]))
    if unknown := [line for line in bom.lines if not line.has_part_number]:
        amount = sum(line.quantity for line in unknown)
        text = f"Parts without a part number, so nobody can know which to buy: {amount}."
        items.append(_item("parts-number", WARNING, text, map(about, unknown)))
    if short := [line for line in bom.lines if line.enough_stock(bom.boards) is False or line.status == "not_found"]:
        evidence = [f"{about(line)}: {f'{line.offer.stock} in stock' if line.offer else line.note}" for line in short]
        amount = sum(line.quantity for line in short)
        text = f"Parts that are not in stock for {number_of(bom.boards, 'board')}: {amount}."
        items.append(_item("parts-stock", WARNING, text, evidence))
    if unclear := [ref for line in bom.lines if line.status in ("no_answer", "unclear") for ref in line.references]:
        not_checked.append(f"Whether these parts are in stock: {listed(unclear)}.")
    if not items:
        stock = " and is in stock" if bom.has_offers and not unclear else ""
        text = f"Every part has a part number{stock}." if bom.lines else "There are no parts to buy."
        items.append(_item("parts", OK, text))
    return items, not_checked


def _pin_items(circuit: Circuit, folder: Path) -> Tuple[List[GateItem], List[str]]:
    """Say whose pins were compared with the datasheet, and whose were not."""
    chips = [part for part in circuit.parts.values() if part.on_board and not part.dnp and kind_of(part) in ("ic", "transistor")]
    if not chips:
        return [], []
    done, open_ = PartChecks(folder).split(chips, folder)
    items = []
    if wrong := [(part, found) for part, found in done if found["result"] == "differs"]:
        items.append(_item(
            "pins-datasheet", BLOCKER, f"Parts whose symbol or footprint is not like the datasheet: {len(wrong)}.",
            [f"{part.reference}: {' '.join(found['wrong'])}" for part, found in wrong],
        ))
    if right := [(part, found) for part, found in done if found["result"] == "matches"]:
        items.append(_item(
            "pins-datasheet", OK, f"Parts whose pins are those of the datasheet: {len(right)}.",
            [f"{part.reference}: {found['datasheet']}, page {', '.join(map(str, found['pages']))}" for part, found in right],
        ))
    names = [part.reference for part in open_]
    return items, [f"Whether the pins of {listed(names)} are those of the datasheet. They were not compared, or without a clear result."] if names else []


# --------------------------------------------------------------- the check


def check_content(content: Content, limits: Optional[Limits], bom: Optional[Bom]) -> Tuple[Gate, Found]:
    """Check a design that was already read.  See :func:`check_for_order`."""
    found = _ask_kicad(content, limits)
    items, not_checked = list(found.items), list(found.not_checked)
    if found.circuit is not None:
        for more, unknown in (_part_items(found.circuit, bom), _pin_items(found.circuit, content.board.folder)):
            items += more
            not_checked += unknown
    not_checked += [
        "Whether each footprint has the size of the part that is bought.",
        "Whether each part is turned the way the assembler expects. Look at the assembler's preview before you pay.",
    ]
    items.sort(key=lambda item: (BLOCKER, WARNING, OK).index(item.status))
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    return Gate(content.board.root.stem, content.digest, items, not_checked, found.limits, found.kicad, now), found


def check_for_order(path: str | os.PathLike, limits: Optional[Limits] = None, bom: Optional[Bom] = None) -> Gate:
    """Check whether the board of the project at *path* can be ordered.

    Changes that are not saved in an open KiCad are included.  Nothing in the
    project is changed.

    Args:
        limits: What the board maker can make.  Without it, JLCPCB's standard
                service for the number of layers of the board.
        bom:    A parts list with offers, to check the stock of the parts.

    Raises:
        KiCadError: There is no board, or KiCad cannot check it.
    """
    return check_content(read_content(board_of(path)), limits, bom)[0]
