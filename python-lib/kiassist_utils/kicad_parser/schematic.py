"""Reads KiCad schematic sheets (.kicad_sch).

Sheets are only read here.  Changes go through
:mod:`kiassist_utils.kicad.drafts`, which lets KiCad write its own files.

Typical usage::

    sch = Schematic.load("myproject.kicad_sch")
    resistors = sch.find_symbols(value="10k")
    where = sch.get_pin_positions("U1")
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Tuple

from ..kicad.geometry import turned
from .models import KiUUID, Position, Property
from .sexpr import SExpr, parse
from ._helpers import _atom, _find, _find_all, _parse_position, _parse_property


def _place(tree: List[SExpr]) -> Position:
    at = _find(tree, "at")
    return _parse_position(at) if at else Position(0, 0)


def _uuid(tree: List[SExpr]) -> KiUUID:
    return KiUUID(str(_atom(tree, "uuid", "")))


def _text(value: object) -> str:
    """Return a value as KiCad shows it: ``~`` stands for nothing."""
    return "" if value == "~" else str(value)


def _yes(tree: List[SExpr], tag: str, default: bool = False) -> bool:
    node = _find(tree, tag)
    if node is None:
        return default
    return len(node) < 2 or str(node[1]) == "yes"


def _property(properties: List[Property], key: str) -> str:
    return next((entry.value for entry in properties if entry.key == key), "")


@dataclass
class TitleBlock:
    """The title block of a sheet."""

    title: str = ""
    date: str = ""
    revision: str = ""
    company: str = ""
    comments: Dict[int, str] = field(default_factory=dict)

    @classmethod
    def from_tree(cls, tree: List[SExpr]) -> "TitleBlock":
        return cls(
            *(str(_atom(tree, tag, "")) for tag in ("title", "date", "rev", "company")),
            comments={int(node[1]): str(node[2]) for node in _find_all(tree, "comment") if len(node) > 2},
        )


@dataclass
class Wire:
    """A wire or a bus."""

    pts: List[Position] = field(default_factory=list)
    uuid: KiUUID = field(default_factory=KiUUID)

    @classmethod
    def from_tree(cls, tree: List[SExpr]) -> "Wire":
        points = _find_all(_find(tree, "pts") or [], "xy")
        return cls([Position(float(point[1]), float(point[2])) for point in points], _uuid(tree))


@dataclass
class Marker:
    """A junction or a no-connect flag."""

    position: Position = field(default_factory=lambda: Position(0, 0))
    uuid: KiUUID = field(default_factory=KiUUID)

    @classmethod
    def from_tree(cls, tree: List[SExpr]) -> "Marker":
        return cls(_place(tree), _uuid(tree))


@dataclass
class Label:
    """A local, global or hierarchical label."""

    text: str = ""
    position: Position = field(default_factory=lambda: Position(0, 0))
    shape: str = ""  #: direction of a global or hierarchical label
    uuid: KiUUID = field(default_factory=KiUUID)

    @classmethod
    def from_tree(cls, tree: List[SExpr]) -> "Label":
        return cls(str(tree[1]) if len(tree) > 1 else "", _place(tree), str(_atom(tree, "shape", "")), _uuid(tree))


@dataclass
class Sheet:
    """A sheet symbol, which stands for another file."""

    position: Position = field(default_factory=lambda: Position(0, 0))
    size: Tuple[float, float] = (0.0, 0.0)
    properties: List[Property] = field(default_factory=list)
    pins: List[Label] = field(default_factory=list)
    uuid: KiUUID = field(default_factory=KiUUID)

    @property
    def name(self) -> str:
        return _property(self.properties, "Sheetname") or _property(self.properties, "Sheet name")

    @property
    def file(self) -> str:
        return _property(self.properties, "Sheetfile") or _property(self.properties, "Sheet file")

    @classmethod
    def from_tree(cls, tree: List[SExpr]) -> "Sheet":
        size = _find(tree, "size") or ["size", 0, 0]
        pins = []
        for node in _find_all(tree, "pin"):
            pin = Label.from_tree(node)
            pin.shape = str(node[2]) if len(node) > 2 and not isinstance(node[2], list) else ""
            pins.append(pin)
        return cls(_place(tree), (float(size[1]), float(size[2])), [_parse_property(node) for node in _find_all(tree, "property")], pins, _uuid(tree))


@dataclass
class SymbolPin:
    """A pin; its position is on the sheet once the symbol is placed."""

    number: str
    name: str
    type: str
    position: Position
    unit: int = 0  #: 0 when all units share it
    style: int = 0  #: 0 when all body styles share it
    hidden: bool = False


@dataclass
class LibSymbol:
    """The copy of a library symbol that a sheet keeps for its parts."""

    name: str = ""
    is_power: bool = False
    pins: List[SymbolPin] = field(default_factory=list)  #: y points up, as in the library
    unit_count: int = 1

    @classmethod
    def from_tree(cls, tree: List[SExpr]) -> "LibSymbol":
        symbol = cls(str(tree[1]) if len(tree) > 1 else "", _find(tree, "power") is not None)
        for part in _find_all(tree, "symbol"):
            unit, style = _unit_and_style(str(part[1]))
            symbol.unit_count = max(symbol.unit_count, unit)
            for node in _find_all(part, "pin"):
                symbol.pins.append(SymbolPin(
                    _text(_atom(node, "number", "")), _text(_atom(node, "name", "")),
                    str(node[1]) if len(node) > 1 else "", _place(node), unit, style,
                    _yes(node, "hide") or "hide" in node,
                ))
        return symbol


def _unit_and_style(name: str) -> Tuple[int, int]:
    """Read the unit and body style from a name such as ``LM358_2_1``."""
    words = name.rsplit("_", 2)
    if len(words) == 3 and words[1].isdigit() and words[2].isdigit():
        return int(words[1]), int(words[2])
    return 0, 0


@dataclass
class SchematicSymbol:
    """A part placed on a sheet."""

    lib_id: str = ""
    lib_name: str = ""  #: the name of the sheet's own copy, when it differs from *lib_id*
    position: Position = field(default_factory=lambda: Position(0, 0))
    mirror: str = ""  #: "x", "y" or both
    unit: int = 1
    style: int = 1
    in_bom: bool = True
    on_board: bool = True
    dnp: bool = False
    exclude_from_sim: bool = False
    properties: List[Property] = field(default_factory=list)
    alternates: Dict[str, str] = field(default_factory=dict)  #: pin number -> the function in use
    uuid: KiUUID = field(default_factory=KiUUID)
    #: Reference and unit on each use of the sheet, by the ids of the sheets that lead there.
    instances: Dict[str, Tuple[str, int]] = field(default_factory=dict)

    @property
    def reference(self) -> str:
        return _property(self.properties, "Reference")

    @property
    def value(self) -> str:
        return _text(_property(self.properties, "Value"))

    @property
    def footprint(self) -> str:
        return _property(self.properties, "Footprint")

    @classmethod
    def from_tree(cls, tree: List[SExpr]) -> "SchematicSymbol":
        mirror = _find(tree, "mirror") or []
        return cls(
            lib_id=str(_atom(tree, "lib_id", "")),
            lib_name=str(_atom(tree, "lib_name", "")),
            position=_place(tree),
            mirror="".join(str(axis) for axis in mirror[1:]),
            unit=int(_atom(tree, "unit", 1)),
            style=int(_atom(tree, "body_style", _atom(tree, "convert", 1))) or 1,
            in_bom=_yes(tree, "in_bom", True),
            on_board=_yes(tree, "on_board", True),
            dnp=_yes(tree, "dnp"),
            exclude_from_sim=_yes(tree, "exclude_from_sim"),
            properties=[_parse_property(node) for node in _find_all(tree, "property")],
            alternates={
                str(pin[1]): str(_atom(pin, "alternate")) for pin in _find_all(tree, "pin") if _find(pin, "alternate")
            },
            uuid=_uuid(tree),
            instances={
                str(use[1]): (str(_atom(use, "reference", "")), int(_atom(use, "unit", 1)))
                for project in _find_all(_find(tree, "instances") or [], "project") for use in _find_all(project, "path")
            },
        )

    def on(self, path: str) -> "SchematicSymbol":
        """Return this symbol as it is on one use of its sheet."""
        reference, unit = self.instances.get(path, ("", self.unit))
        if not reference:
            return self
        others = [entry for entry in self.properties if entry.key != "Reference"]
        return replace(self, unit=unit, properties=[Property("Reference", reference), *others])

    def to_sheet(self, position: Position) -> Position:
        """Return where a point of the library symbol is on the sheet."""
        quarter_turns = round(self.position.angle / 90)
        x, y = turned((position.x, -position.y), quarter_turns, "x" in self.mirror, "y" in self.mirror)
        return Position(round(self.position.x + x, 6), round(self.position.y + y, 6))


_LISTS = {
    "wire": ("wires", Wire), "bus": ("buses", Wire), "junction": ("junctions", Marker),
    "no_connect": ("no_connects", Marker), "label": ("labels", Label), "global_label": ("global_labels", Label),
    "hierarchical_label": ("hierarchical_labels", Label), "sheet": ("sheets", Sheet),
    "symbol": ("symbols", SchematicSymbol),
}


@dataclass
class Schematic:
    """One sheet.  All positions are in millimetres and y points down."""

    version: int = 0
    generator: str = ""
    generator_version: str = ""
    uuid: KiUUID = field(default_factory=KiUUID)
    paper: str = "A4"
    title_block: Optional[TitleBlock] = None
    lib_symbols: List[LibSymbol] = field(default_factory=list)
    wires: List[Wire] = field(default_factory=list)
    buses: List[Wire] = field(default_factory=list)
    junctions: List[Marker] = field(default_factory=list)
    no_connects: List[Marker] = field(default_factory=list)
    labels: List[Label] = field(default_factory=list)
    global_labels: List[Label] = field(default_factory=list)
    hierarchical_labels: List[Label] = field(default_factory=list)
    sheets: List[Sheet] = field(default_factory=list)
    symbols: List[SchematicSymbol] = field(default_factory=list)

    @classmethod
    def load(cls, path: str | os.PathLike) -> "Schematic":
        """Read a sheet.

        Raises:
            FileNotFoundError: If *path* does not exist.
            ValueError: If the file is not a KiCad schematic.
        """
        return cls.from_tree(parse(Path(path).read_text(encoding="utf-8")))

    @classmethod
    def from_tree(cls, tree: List[SExpr]) -> "Schematic":
        if not tree or tree[0] != "kicad_sch":
            raise ValueError("Not a valid KiCad schematic file (expected 'kicad_sch' root tag)")
        title_block = _find(tree, "title_block")
        sheet = cls(
            version=int(_atom(tree, "version", 0)),
            generator=str(_atom(tree, "generator", "")),
            generator_version=str(_atom(tree, "generator_version", "")),
            uuid=_uuid(tree),
            paper=str(_atom(tree, "paper", "A4")),
            title_block=TitleBlock.from_tree(title_block) if title_block else None,
            lib_symbols=[LibSymbol.from_tree(node) for node in _find_all(_find(tree, "lib_symbols") or [], "symbol")],
        )
        for node in tree[1:]:
            if isinstance(node, list) and node and node[0] in _LISTS:
                name, kind = _LISTS[node[0]]
                getattr(sheet, name).append(kind.from_tree(node))
        return sheet

    def find_symbols(
        self,
        reference: Optional[str] = None,
        value: Optional[str] = None,
        lib_id: Optional[str] = None,
    ) -> List[SchematicSymbol]:
        """Return the symbols that match every filter given."""
        return [
            symbol for symbol in self.symbols
            if (reference is None or symbol.reference == reference)
            and (value is None or symbol.value == value)
            and (lib_id is None or symbol.lib_id == lib_id)
        ]

    def definition_of(self, symbol: SchematicSymbol) -> Optional[LibSymbol]:
        name = symbol.lib_name or symbol.lib_id
        return next((entry for entry in self.lib_symbols if entry.name == name), None)

    def pins_of(self, symbol: SchematicSymbol) -> Iterator[SymbolPin]:
        """Yield the pins of the placed unit, where they are on the sheet."""
        definition = self.definition_of(symbol)
        for pin in definition.pins if definition else ():
            if pin.unit in (0, symbol.unit) and pin.style in (0, symbol.style):
                yield SymbolPin(
                    pin.number, symbol.alternates.get(pin.number, pin.name), pin.type,
                    symbol.to_sheet(pin.position), pin.unit, pin.style, pin.hidden,
                )

    def get_pin_positions(self, reference: str) -> Dict[str, Position]:
        """Return where each pin of a part is, over all its units on this sheet."""
        found: Dict[str, Position] = {}
        for symbol in self.find_symbols(reference=reference):
            for pin in self.pins_of(symbol):
                found.setdefault(pin.number, pin.position)
        return found

    def get_connected_nets(self) -> Dict[str, List[str]]:
        """Return the named nets of this sheet with their pins as ``"R1:2"``.

        This only follows wires on one sheet, and leaves out nets without a
        label or power symbol.  KiCad knows better:
        :func:`kiassist_utils.kicad.circuit.read_circuit`.
        """
        nets = _Nets()
        wires = [[_key(point) for point in wire.pts] for wire in self.wires if wire.pts]
        for wire in wires:
            for point in wire[1:]:
                nets.join(wire[0], point)
        for point in [_key(junction.position) for junction in self.junctions]:
            for wire in wires:
                if _is_on(point, wire):
                    nets.join(wire[0], point)

        names: List[Tuple[str, Tuple[int, int]]] = []  # power and global names win over local ones
        pins: List[Tuple[str, Tuple[int, int]]] = []
        for symbol in self.symbols:
            definition = self.definition_of(symbol)
            for pin in self.pins_of(symbol):
                if definition.is_power:
                    if pin.type == "power_in":  # PWR_FLAG has an output, and names nothing
                        names.append((symbol.value, _key(pin.position)))
                elif not symbol.reference.startswith("#"):
                    pins.append((f"{symbol.reference}:{pin.number}", _key(pin.position)))
                    if pin.hidden and pin.type == "power_in":  # joins the net of its name
                        names.append((pin.name, _key(pin.position)))
        for label in (*self.global_labels, *self.labels, *self.hierarchical_labels):
            point = _key(label.position)
            names.append((label.text, point))
            for wire in wires:
                if _is_on(point, wire):
                    nets.join(wire[0], point)

        # The same name in two places is one net.
        found: Dict[str, List[str]] = {}
        first: Dict[str, Tuple[int, int]] = {}
        for name, point in names:
            nets.join(first.setdefault(name, point), point)
        name_of: Dict[Tuple[int, int], str] = {}
        for name, point in names:
            found.setdefault(name_of.setdefault(nets.root(point), name), [])
        for pin, point in pins:
            net = name_of.get(nets.root(point))
            if net is not None and pin not in found[net]:
                found[net].append(pin)
        return found


def _key(position: Position) -> Tuple[int, int]:
    """Return a position in units of 0.1 µm, the resolution of sheets."""
    return round(position.x * 10_000), round(position.y * 10_000)


def _is_on(point: Tuple[int, int], wire: List[Tuple[int, int]]) -> bool:
    x, y = point
    for (x1, y1), (x2, y2) in zip(wire, wire[1:]):
        if min(x1, x2) <= x <= max(x1, x2) and min(y1, y2) <= y <= max(y1, y2):
            if (x2 - x1) * (y - y1) == (y2 - y1) * (x - x1):
                return True
    return False


class _Nets:
    """Points that are connected to each other."""

    def __init__(self) -> None:
        self._parent: Dict[Tuple[int, int], Tuple[int, int]] = {}

    def root(self, point: Tuple[int, int]) -> Tuple[int, int]:
        parent = self._parent.setdefault(point, point)
        while parent != self._parent[parent]:
            parent = self._parent[parent]
        self._parent[point] = parent
        return parent

    def join(self, one: Tuple[int, int], other: Tuple[int, int]) -> None:
        self._parent[self.root(other)] = self.root(one)
