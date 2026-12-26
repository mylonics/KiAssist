"""The parts of a schematic, their pins, and the nets that join them.

KiCad 11 works out the nets, so hierarchical sheets, labels and power symbols
are all taken care of.  Checks, requirements, the bill of materials and the
power tree read a design from here.
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
import threading
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Tuple

from ..kicad_parser.schematic import Schematic
from ..progress import say
from .changeset import sheet_key
from .cli import MIN_API_VERSION, find_kicad_cli
from .design import Design, Files, current_file, find_design, read_current, read_saved, write_copy
from .geometry import mm
from .session import KiCadError, windowless
from .values import is_ground, rail_voltage

logger = logging.getLogger(__name__)

#: What KiCad calls the kinds of pins, by their number in its API.
_PIN_KINDS = {
    1: "input", 2: "output", 3: "bidirectional", 4: "tri_state", 5: "passive", 6: "free", 7: "unspecified",
    8: "power_in", 9: "power_out", 10: "open_collector", 11: "open_emitter", 12: "no_connect",
}


def reference_key(reference: str) -> Tuple[str, int]:
    """Sort ``R2`` before ``R10``."""
    match = re.fullmatch(r"(.*?)(\d*)", reference)
    return match[1], int(match[2] or 0)


def told_apart(reference: str, identity: str) -> str:
    """Return a name for one of several parts with the same reference, by the id of its symbol."""
    return f"{reference} {identity}"


def reference_of(name: str) -> str:
    """Return the reference in a name of :func:`told_apart`.  Any other name is one already."""
    return name.partition(" ")[0]


def has_number(reference: str) -> bool:
    """False for ``R?``, as KiCad calls a part until it gets a number."""
    return reference[-1:].isdigit()


def short_net_name(net: str) -> str:
    """Return the name of a net without its sheet, for comparing: ``SDA`` for ``/Sensors/sda``."""
    net = net.strip()
    return (net.rsplit("/", 1)[-1] if net.startswith("/") else net).upper()


@dataclass(frozen=True)
class Pin:
    """One pin of a part, and the net it is on."""

    part: str  #: reference of the part
    number: str
    name: str = ""
    kind: str = "passive"  #: one of the values of ``_PIN_KINDS``
    net: str = ""  #: empty when nothing is connected
    unit: int = 1  #: of the symbol that it is drawn at

    @property
    def id(self) -> str:
        """``U1.7``, as people write it."""
        return f"{self.part}.{self.number}"


@dataclass(frozen=True)
class Place:
    """Where one unit of a part is drawn.  Lengths are in millimetres and y points down."""

    sheet: str
    x: float
    y: float
    angle: int = 0
    unit: int = 1


@dataclass
class Part:
    """One part with all its units."""

    reference: str
    value: str = ""
    lib_id: str = ""
    footprint: str = ""
    datasheet: str = ""
    description: str = ""
    keywords: str = ""
    #: Other fields, by name: MPN, Tolerance, LCSC ...
    fields: Dict[str, str] = field(default_factory=dict)
    pins: List[Pin] = field(default_factory=list)
    sheet: str = "/"  #: the sheet of its first unit
    places: Tuple[Place, ...] = ()  #: one for each unit
    #: KiCad's id of each unit, to select it.
    ids: Tuple[str, ...] = ()
    unit_count: int = 1  #: how many units it has, whether they are placed or not
    in_bom: bool = True
    on_board: bool = True
    dnp: bool = False

    @property
    def shared_by(self) -> int:
        """Say how many parts have this reference, as several called ``R?`` are read as one."""
        return max(Counter(place.unit for place in self.places).values(), default=1)

    @property
    def prefix(self) -> str:
        """``R`` for ``R12``."""
        return reference_key(self.reference)[0]

    def field_named(self, *names: str) -> str:
        """Return the first field with one of *names*, however it is written."""
        wanted = [_plain(name) for name in names]
        fields = {_plain(name): text for name, text in self.fields.items()}
        return next((fields[name] for name in wanted if fields.get(name)), "")

    def name_of_field(self, *names: str) -> str:
        """Return how this part writes the first of *names* that it has a field for, or ``""``."""
        written = {_plain(name): name for name in self.fields}
        return next((written[_plain(name)] for name in names if _plain(name) in written), "")

    def pin(self, name_or_number: str) -> Optional[Pin]:
        """Return the pin with this number, or else with this name."""
        for attribute in ("number", "name"):
            for pin in self.pins:
                if getattr(pin, attribute).upper() == name_or_number.upper():
                    return pin
        return None

    def nets(self) -> List[str]:
        """Return the nets this part is on, each once."""
        return list(dict.fromkeys(pin.net for pin in self.pins if pin.net))

    def other_net(self, net: str) -> str:
        """Return the net on the other side of a part with two nets, or ``""``."""
        nets = self.nets()
        return next(other for other in nets if other != net) if len(nets) == 2 and net in nets else ""


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


class Circuit:
    """All parts of a schematic and the nets between them."""

    def __init__(self, parts: Iterable[Part], supplies: Iterable[str] = ()) -> None:
        self.parts: Dict[str, Part] = {
            part.reference: part for part in sorted(parts, key=lambda part: reference_key(part.reference))
        }
        self.nets: Dict[str, List[Pin]] = {}
        for part in self.parts.values():
            for pin in part.pins:
                if pin.net:
                    self.nets.setdefault(pin.net, []).append(pin)
        self._supplies = set(supplies)

    def part_of(self, pin: Pin) -> Part:
        return self.parts[pin.part]

    def parts_on(self, net: str, prefix: str = "") -> List[Part]:
        """Return the parts on *net*, each once, that count for a check.

        Parts that are not placed ("do not populate") are left out.
        """
        found = dict.fromkeys(pin.part for pin in self.nets.get(net, []))
        parts = (self.parts[reference] for reference in found)
        return [part for part in parts if not part.dnp and (not prefix or part.prefix == prefix)]

    def is_supply(self, net: str) -> bool:
        """Say if *net* is a supply or a ground."""
        return bool(net) and (net in self._supplies or is_ground(net) or rail_voltage(net) is not None)

    def is_ground(self, net: str) -> bool:
        return bool(net) and is_ground(net)

    def supplies(self) -> List[str]:
        """Return the supply nets that are not a ground."""
        return [net for net in sorted(self.nets) if self.is_supply(net) and not is_ground(net)]

    def between(self, net: str, prefix: str) -> List[Tuple[Part, str]]:
        """Return the two-sided parts on *net* and the net on their other side.

        ``between("/SDA", "R")`` finds the pull-up and any series resistor.
        """
        return [(part, other) for part in self.parts_on(net, prefix) if (other := part.other_net(net))]


# --------------------------------------------------------------- reading


def circuit_of(schematic: Any) -> Circuit:
    """Read the circuit from a schematic that is open in KiCad."""
    from kipy.proto.schematic import schematic_types_pb2 as types

    power_types = {number for name, number in types.SchematicSymbolType.items() if "POWER" in name}
    names: Dict[Tuple[str, str], str] = {}
    for net in schematic.get_netlist():
        name = "" if net.name.startswith("unconnected-(") else net.name
        for on_sheet in net.sheets:
            key = sheet_key(on_sheet.path)
            for item in on_sheet.items:
                names[key, item.value] = name

    parts: Dict[str, Part] = {}
    supplies = set()
    for symbol in schematic.get_symbols():
        key, definition, reference = sheet_key(symbol.path), symbol.definition, symbol.reference
        placed = [(pin, names[key, pin.id.value]) for pin in definition.pins if (key, pin.id.value) in names]
        if definition.type in power_types or reference.startswith("#"):
            supplies.update(net for _, net in placed if net)
            continue
        part = parts.get(reference)
        if part is None:
            attributes = symbol.attributes
            part = parts[reference] = Part(
                reference=reference, value=symbol.value, lib_id=str(definition.id),
                footprint=symbol.footprint_field.text.value, datasheet=symbol.datasheet_field.text.value.strip("~"),
                description=symbol.description_field.text.value, keywords=definition.keywords,
                fields={f.name: f.text.value for f in symbol.user_fields}, sheet=symbol.path.path_human_readable or "/",
                in_bom=not attributes.exclude_from_bill_of_materials, on_board=not attributes.exclude_from_board,
                dnp=attributes.do_not_populate, unit_count=max(definition.unit_count, 1),
            )
        part.ids += (symbol.id.value,)
        part.places += (Place(
            symbol.path.path_human_readable or "/", mm(symbol.position.x), mm(symbol.position.y),
            max(symbol.transform.orientation - 1, 0) * 90, symbol.unit or 1,
        ),)
        known = {pin.number for pin in part.pins}
        part.pins += [
            Pin(reference, pin.number, pin.name.strip("~"), _PIN_KINDS.get(pin.electrical_type, "unspecified"), net, symbol.unit or 1)
            for pin, net in placed if pin.number not in known
        ]
    for part in parts.values():
        part.pins.sort(key=lambda pin: reference_key(pin.number))
    return Circuit(parts.values(), supplies)


#: The design last asked for, since questions about one design come in a row.
_last: Optional[Tuple[Path, Files, Circuit]] = None
#: Tools that run at the same time mostly want the same circuit.  The first reads it, the others wait for it.
_reading = threading.Lock()


def read_circuit(path: str | os.PathLike) -> Circuit:
    """Return the circuit of the project, schematic or sheet at *path*.

    Changes that are not saved in an open KiCad are included.

    Raises:
        KiCadError: KiCad 11 is not installed, or cannot read the design.
    """
    design = find_design(path)
    if design.is_board:
        design = design.partner()
    try:
        files = read_current(design)
    except KiCadError:  # open in a KiCad that does not answer
        files = read_saved(design)
    return circuit_of_files(design, files)


def circuit_of_files(design: Design, files: Files) -> Circuit:
    """Return the circuit in *files*, a version of the schematic *design*."""
    global _last
    with _reading:
        if _last and _last[:2] == (design.root, files):
            return _last[2]
        if find_kicad_cli(MIN_API_VERSION) is None:
            raise KiCadError("KiAssist needs KiCad 11 or newer to read the nets of a design, and it was not found.")
        say("Reading the schematic")
        with tempfile.TemporaryDirectory(prefix="kiassist-nets-", ignore_cleanup_errors=True) as folder:
            with windowless(write_copy(design, files, Path(folder).resolve())) as kicad:
                circuit = circuit_of(kicad.get_schematic())
        _last = (design.root, files, circuit)
        return circuit


def known_circuit(design: Design, files: Files) -> Optional[Circuit]:
    """Return the circuit in *files* if it is the one that was read last."""
    last = _last
    return last[2] if last and last[:2] == (design.root, files) else None


def remember_circuit(design: Design, files: Files, circuit: Circuit) -> None:
    """Keep the circuit in *files*, which was read in another way, for the next question about it.

    After a change, KiCad names the library symbol of some parts ``":NAME_1"``
    until the file is read again.  Such a circuit is not kept.
    """
    global _last
    if any(part.lib_id.startswith(":") for part in circuit.parts.values()):
        return
    with _reading:
        _last = (design.root, dict(files), circuit)


# ------------------------------------------------------------ without KiCad


def sheets_of(design: Design) -> Iterator[Tuple[str, Path, Schematic]]:
    """Yield each use of a sheet with its name, such as ``/Power/``, and its file.

    The references of its parts are those of this use.  A sheet whose file is
    missing is left out.
    """
    root = current_file(design.root)
    waiting: List[Tuple[str, str, Path, Tuple[Path, ...]]] = [("/", "", root, ())]
    while waiting:
        name, ids, path, above = waiting.pop(0)
        try:
            sheet = Schematic.load(path)
        except (OSError, ValueError):
            if not above:
                raise
            continue
        ids = ids or f"/{sheet.uuid.value}"
        yield name, path, replace(sheet, symbols=[symbol.on(ids) for symbol in sheet.symbols])
        for child in sheet.sheets:
            file = child.file.replace("\\", "/")
            # Sheet files are named from the sheet they are on.
            near = path.parent / file
            target = near if near.is_file() else root.parent / file
            if target not in (*above, path):
                waiting.append((f"{name}{child.name}/", f"{ids}/{child.uuid.value}", target, (*above, path)))


def rough_circuit(design: Design) -> Circuit:
    """Read the parts of every sheet without KiCad.

    A net that only runs through a pin of a sheet ends there, and one without a
    name is left out.  So this is for looking at a design, never for a check.
    """
    if design.is_board:
        design = design.partner()
    parts: Dict[str, Part] = {}
    supplies = set()
    for name, _, sheet in sheets_of(design):
        everywhere = {label.text for label in sheet.global_labels}
        placed = []
        for symbol in sheet.symbols:
            definition = sheet.definition_of(symbol)
            if (definition and definition.is_power) or symbol.reference.startswith("#"):
                supplies.add(symbol.value)
            else:
                placed.append(symbol)
        net_of = {
            pin: net if net in everywhere or net in supplies else f"{name}{net}"
            for net, pins in sheet.get_connected_nets().items() for pin in pins
        }
        for symbol in placed:
            definition = sheet.definition_of(symbol)
            fields = {entry.key: entry.value for entry in symbol.properties}
            part = parts.setdefault(symbol.reference, Part(
                reference=symbol.reference, value=symbol.value, lib_id=symbol.lib_id, footprint=symbol.footprint,
                datasheet=fields.get("Datasheet", "").strip("~"), description=fields.get("Description", ""),
                fields={key: text for key, text in fields.items() if key not in _FIXED_FIELDS and not key.startswith("ki_")},
                sheet=name, in_bom=symbol.in_bom, on_board=symbol.on_board, dnp=symbol.dnp,
                unit_count=definition.unit_count if definition else 1,
            ))
            at = symbol.position
            part.places += (Place(name, at.x, at.y, round(at.angle), symbol.unit),)
            known = {pin.number for pin in part.pins}
            part.pins += [
                Pin(part.reference, pin.number, pin.name.strip("~"), pin.type, net_of.get(f"{part.reference}:{pin.number}", ""), symbol.unit)
                for pin in sheet.pins_of(symbol) if pin.number not in known
            ]
    for part in parts.values():
        part.pins.sort(key=lambda pin: reference_key(pin.number))
    return Circuit(parts.values(), supplies)


def look_at(path: str | os.PathLike) -> Tuple[Design, Circuit, str]:
    """Return the design at *path* and its circuit for looking at, never for a check.

    The text says what is missing when KiCad could not work out the nets.

    Raises:
        KiCadError: There is no such design, or it cannot be read at all.
    """
    try:
        design = find_design(path)
    except KiCadError:
        # A sheet can be read even when its project cannot, for example one with several top-level sheets.
        design = Design(Path(os.path.abspath(path)))
        if design.root.suffix != ".kicad_sch" or not design.root.is_file():
            raise
    try:
        circuit = read_circuit(path)
        return design, circuit, _same_name(circuit)
    except KiCadError as exc:
        logger.warning("Reading %s without KiCad: %s", path, exc)
        try:
            circuit = rough_circuit(design)
        except (OSError, ValueError) as error:
            raise KiCadError(f"The schematic could not be read: {error}") from error
        return design, circuit, (
            f"KiCad did not work out the nets: {exc} Nets without a name are missing here, and those that go from "
            "sheet to sheet through sheet pins are shown as separate nets."
        ) + _same_name(circuit, " ")


def _same_name(circuit: Circuit, before: str = "") -> str:
    """Say which parts cannot be told apart, or return ``""``."""
    if not (shared := [part for part in circuit.parts.values() if part.shared_by > 1]):
        return ""
    names = ", ".join(f"{part.reference} ({part.shared_by} parts)" for part in shared)
    return (
        f"{before}Several parts have the same reference: {names}. They are shown as one part here, with the value of one of them "
        "and the pins of all. kicad_draft tells them apart with renumber and \"by\": \"missing\"."
    )


_FIXED_FIELDS = frozenset({"Reference", "Value", "Footprint", "Datasheet", "Description"})
