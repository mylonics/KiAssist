"""Reads KiCad boards (.kicad_pcb).

Boards are only read here.  Changes go through
:mod:`kiassist_utils.kicad.drafts`, which lets KiCad write its own files.
"""

from __future__ import annotations

import gc
import math
import os
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterator, List, Optional, Sequence, Tuple

from .models import Position
from .sexpr import SExpr, parse
from ._helpers import _find, _find_all, _parse_position


#: A line through several points on the board, in mm.  A closed one ends where it starts.
Path2D = List[Tuple[float, float]]
#: KiCad's usual distance from the pads of a part to its courtyard.
_COURTYARD_MM = 0.25


def _text(node: List[SExpr], tag: str, index: int = 1, default: str = "") -> str:
    child = _find(node, tag)
    return str(child[index]) if child and len(child) > index else default


def _number(node: List[SExpr], tag: str, index: int = 1, default: float = 0.0) -> float:
    child = _find(node, tag)
    try:
        return float(child[index]) if child and len(child) > index else default
    except (TypeError, ValueError):
        return default


def _point(node: List[SExpr], tag: str) -> Position:
    child = _find(node, tag)
    return _parse_position(["at", *child[1:]]) if child else Position(0, 0)


@dataclass
class PCBPad:
    """A pad of a placed footprint."""

    number: str = ""
    type: str = ""
    shape: str = ""
    position: Position = field(default_factory=lambda: Position(0, 0))  #: on the board
    width: float = 0.0
    height: float = 0.0
    net: str = ""
    #: Further points of a pad with a shape of its own, on the board.
    outline: List[Position] = field(default_factory=list)
    name: str = ""  #: of the pin in the schematic, such as ``VDD``
    kind: str = ""  #: of the pin in the schematic, such as ``power_in``

    def corners(self) -> List[Position]:
        """Return points around the pad, on the board."""
        angle = math.radians(self.position.angle)
        return [
            _turned(self.position, x * self.width / 2, y * self.height / 2, angle)
            for x, y in ((-1, -1), (1, -1), (1, 1), (-1, 1))
        ] + self.outline


@dataclass
class PCBFootprint:
    """A footprint placed on the board."""

    name: str = ""
    reference: str = ""
    value: str = ""
    layer: str = "F.Cu"
    position: Position = field(default_factory=lambda: Position(0, 0))
    uuid: str = ""
    pads: List[PCBPad] = field(default_factory=list)
    properties: Dict[str, str] = field(default_factory=dict)  #: its fields, by name
    #: The room it needs on ``"F"`` and ``"B"``, as KiCad's courtyard or, without one, a box around its pads.
    courtyard: Dict[str, List[Path2D]] = field(default_factory=dict)
    has_courtyard: bool = True
    board_only: bool = False  #: a hole or a logo, which no schematic knows
    dnp: bool = False  #: not to be populated
    has_areas: bool = False  #: brings copper areas, keepouts or a part of the board outline

    @property
    def side(self) -> str:
        """``"F"`` or ``"B"``, the side it is mounted on."""
        return "B" if self.layer == "B.Cu" else "F"

    def size(self) -> Tuple[float, float]:
        """Return width and height of the room it needs, before it is turned."""
        points = [self.unturned(*point) for path in self.courtyard.get(self.side, ()) for point in path]
        if not points:
            return 0.0, 0.0
        xs, ys = zip(*points)
        return round(max(xs) - min(xs), 3), round(max(ys) - min(ys), 3)

    def unturned(self, x: float, y: float) -> Tuple[float, float]:
        """Return a point of the board as seen from the footprint, before it is turned."""
        point = _turned(Position(0, 0), x - self.position.x, y - self.position.y, -math.radians(self.position.angle))
        return point.x, point.y

    def moved(self, position: Position, layer: str) -> "PCBFootprint":
        """Return it at another place, turned as *position* says, on the side of *layer*."""
        flip = -1 if (layer == "B.Cu") != (self.side == "B") else 1  # the file has it mirrored from top to bottom
        angle = math.radians(position.angle)

        def at(x: float, y: float) -> Position:
            x, y = self.unturned(x, y)
            return _turned(position, x, y * flip, angle)

        def moved_pad(pad: PCBPad) -> PCBPad:
            place = at(pad.position.x, pad.position.y)
            place.angle = (position.angle + flip * (pad.position.angle - self.position.angle)) % 360
            return replace(pad, position=place, outline=[at(point.x, point.y) for point in pad.outline])

        return replace(
            self, position=position, layer=layer, pads=[moved_pad(pad) for pad in self.pads],
            courtyard={
                side if flip == 1 else {"F": "B", "B": "F"}[side]: [
                    [(point.x, point.y) for point in (at(*corner) for corner in path)] for path in paths
                ]
                for side, paths in self.courtyard.items()
            },
        )

    def middle(self) -> Position:
        """Return the middle of its pads, which can be far from :attr:`position` on a connector."""
        points = [point for pad in self.pads for point in pad.corners()]
        if not points:
            return self.position
        xs, ys = [point.x for point in points], [point.y for point in points]
        return Position(round((min(xs) + max(xs)) / 2, 6), round((min(ys) + max(ys)) / 2, 6), self.position.angle)


@dataclass
class PCBTrack:
    """A straight or curved piece of track."""

    start: Position = field(default_factory=lambda: Position(0, 0))
    end: Position = field(default_factory=lambda: Position(0, 0))
    width: float = 0.25
    layer: str = "F.Cu"
    net: str = ""
    uuid: str = ""
    length: float = 0.0  #: in mm, along the curve


@dataclass
class PCBVia:
    position: Position = field(default_factory=lambda: Position(0, 0))
    drill: float = 0.8
    size: float = 1.6
    layer_from: str = "F.Cu"
    layer_to: str = "B.Cu"
    net: str = ""
    uuid: str = ""


@dataclass
class PCBZone:
    """A copper area, or an area where something is not allowed."""

    net: str = ""
    name: str = ""
    layers: List[str] = field(default_factory=list)  #: can have ``*.Cu`` and ``F&B.Cu``
    outline: List[Path2D] = field(default_factory=list)
    #: The copper on each layer in mm², or ``None`` when the board was read without it.
    filled: Optional[Dict[str, float]] = field(default_factory=dict)
    #: What a keepout does not allow: ``tracks``, ``vias``, ``pads``, ``copperpour``, ``footprints``.
    forbids: FrozenSet[str] = frozenset()

    def on(self, layer: str) -> bool:
        return layer in self.layers or "*.Cu" in self.layers or (
            "F&B.Cu" in self.layers and layer in ("F.Cu", "B.Cu")
        )


@dataclass
class PCBMaterial:
    """A layer of the stackup: copper, what is between it, or solder mask."""

    name: str = ""
    type: str = ""
    thickness: float = 0.0
    material: str = ""
    epsilon_r: float = 0.0
    loss_tangent: float = 0.0

    @property
    def is_copper(self) -> bool:
        return self.name.endswith(".Cu")


@dataclass
class PCBBoard:
    """What is on a board."""

    version: int = 0
    generator: str = ""
    layers: List[str] = field(default_factory=list)  #: copper layers from front to back
    nets: List[str] = field(default_factory=list)
    footprints: List[PCBFootprint] = field(default_factory=list)
    tracks: List[PCBTrack] = field(default_factory=list)
    vias: List[PCBVia] = field(default_factory=list)
    poured: List[str] = field(default_factory=list)  #: nets with a copper area
    edge: List[Position] = field(default_factory=list)  #: points on the outline
    outline: List[Path2D] = field(default_factory=list)  #: the lines on Edge.Cuts, with cutouts, in no order
    zones: List[PCBZone] = field(default_factory=list)
    thickness: float = 0.0
    stackup: List[PCBMaterial] = field(default_factory=list)  #: from front to back, empty when the file has none

    @classmethod
    def load(cls, path: str | os.PathLike) -> "PCBBoard":
        """Read the board at *path*.

        Raises:
            FileNotFoundError: If *path* does not exist.
            ValueError: If the file is not a KiCad board.
        """
        return cls.from_text(Path(path).read_text(encoding="utf-8"))

    @classmethod
    def from_text(cls, text: str, fills: bool = True) -> "PCBBoard":
        """Read the board in *text*, what is in a ``.kicad_pcb`` file.

        Args:
            fills: Also read how much copper KiCad filled into each zone.  Its
                   shape is up to half of the file, and hardly anybody asks for it.

        Raises:
            ValueError: This is not a KiCad board.
        """
        with _no_collecting():
            tree = parse(_without(text, "embedded_files", *(() if fills else ("filled_polygon",))))
            if not tree or tree[0] != "kicad_pcb":
                raise ValueError("Not a valid KiCad PCB file (expected 'kicad_pcb' root tag)")
            board = cls._from_tree(tree)
        if not fills:
            for zone in board.zones:
                zone.filled = None
        return board

    def get_footprint(self, reference: str) -> Optional[PCBFootprint]:
        return next((fp for fp in self.footprints if fp.reference == reference), None)

    @classmethod
    def _from_tree(cls, tree: List[SExpr]) -> "PCBBoard":
        # Up to KiCad 9 a board lists its nets and refers to them by number:
        # (net 5 "GND").  Since KiCad 10 every item has the name: (net "GND").
        names: Dict[str, str] = {
            str(node[1]): str(node[2]) for node in _find_all(tree, "net") if len(node) > 2
        }

        def net_of(node: List[SExpr]) -> str:
            child = _find(node, "net")
            if not child or len(child) < 2:
                return ""
            return str(child[2]) if len(child) > 2 else names.get(str(child[1]), "" if names else str(child[1]))

        layers = _find(tree, "layers") or []
        board = cls(
            version=int(_number(tree, "version")),
            generator=_text(tree, "generator"),
            layers=[
                str(layer[1]) for layer in layers[1:]
                if isinstance(layer, list) and len(layer) > 1 and str(layer[1]).endswith(".Cu")
            ],
        )
        for node in _find_all(tree, "footprint"):
            footprint = read_footprint(node, net_of)
            board.footprints.append(footprint)
            edges, areas = _drawings(node, "Edge.Cuts", footprint.position), _find_all(node, "zone")
            footprint.has_areas = bool(edges or areas)
            board.outline += edges
            # Up to KiCad 10 the areas of a footprint are where they are on the board, like those of the board.
            origin = footprint.position if _find(node, "transform") else None
            board.zones += [_zone(zone, net_of(zone), origin) for zone in areas]
        for node in [*_find_all(tree, "segment"), *_find_all(tree, "arc")]:
            start, end = _point(node, "start"), _point(node, "end")
            line = [(start.x, start.y), (end.x, end.y)]
            if node[0] == "arc" and _find(node, "mid"):
                middle = _point(node, "mid")
                line = _arc(line[0], (middle.x, middle.y), line[1])
            board.tracks.append(PCBTrack(
                start=start, end=end, width=_number(node, "width", default=0.25),
                layer=_text(node, "layer", default="F.Cu"), net=net_of(node), uuid=_text(node, "uuid"),
                length=sum(map(math.dist, line, line[1:])),
            ))
        for node in _find_all(tree, "via"):
            board.vias.append(PCBVia(
                position=_point(node, "at"), size=_number(node, "size", default=1.6),
                drill=_number(node, "drill", default=0.8), layer_from=_text(node, "layers", 1, "F.Cu"),
                layer_to=_text(node, "layers", 2, "B.Cu"), net=net_of(node), uuid=_text(node, "uuid"),
            ))
        own_zones = [_zone(node, net_of(node)) for node in _find_all(tree, "zone")]
        board.zones += own_zones
        board.poured = sorted({zone.net for zone in own_zones if not zone.forbids} - {""})
        board.edge = _outline_points(tree)
        board.outline += _drawings(tree, "Edge.Cuts")
        board.thickness = _number(_find(tree, "general") or [], "thickness")
        board.stackup = _stackup(tree)
        used: List[Any] = [*(pad for fp in board.footprints for pad in fp.pads), *board.tracks, *board.vias]
        found = {*names.values(), *(item.net for item in used), *(net_of(z) for z in _find_all(tree, "zone"))}
        board.nets = sorted(found - {""})
        return board


@contextmanager
def _no_collecting() -> Iterator[None]:
    """Keep Python from looking for garbage while a board becomes millions of lists, and none of them is any."""
    was_on = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was_on:
            gc.enable()


def _without(text: str, *tags: str) -> str:
    """Leave out the lists with *tags*, which KiCad begins and ends on lines of their own.

    A file that is written in another way stays as it is.
    """
    for tag in tags:
        kept, position = [], 0
        while (start := text.find(f"({tag}\n", position)) >= 0:
            indent = text[text.rfind("\n", 0, start) + 1:start]
            end = text.find(f"\n{indent})", start)
            if end < 0 or indent.strip():
                return text
            kept.append(text[position:start])
            position = end + len(indent) + 2
        text = "".join([*kept, text[position:]])
    return text


def read_footprint(node: List[SExpr], net_of: Any = lambda node: "") -> PCBFootprint:
    """Read a footprint of a board, or the one of a ``.kicad_mod`` file, which lies at 0, 0 on the front."""
    properties = {str(p[1]): str(p[2]) for p in _find_all(node, "property") if len(p) > 2}
    position = _placement(node)
    footprint = PCBFootprint(
        name=str(node[1]) if len(node) > 1 else "",
        reference=properties.get("Reference", ""), value=properties.get("Value", ""),
        layer=_text(node, "layer", default="F.Cu"), position=position, uuid=_text(node, "uuid"),
        pads=[_pad(pad, position, net_of(pad)) for pad in _find_all(node, "pad")], properties=properties,
        board_only="board_only" in (_find(node, "attr") or ()), dnp="dnp" in (_find(node, "attr") or ()),
    )
    found = {side: _drawings(node, f"{side}.CrtYd", position) for side in "FB"}
    footprint.courtyard = {side: paths for side, paths in found.items() if paths}
    if footprint.side not in footprint.courtyard:
        footprint.has_courtyard = False
        around = [(point.x, point.y) for pad in footprint.pads for point in pad.corners()]
        around += [point for path in _drawings(node, f"{footprint.side}.Fab", position) for point in path]
        if around:
            footprint.courtyard[footprint.side] = [_box_around(around, position)]
    return footprint


def _box_around(points: Sequence[Tuple[float, float]], origin: Position) -> Path2D:
    """Return the box around *points* that is turned like the footprint at *origin*, with the usual room."""
    xs, ys = zip(*(PCBFootprint(position=origin).unturned(*point) for point in points))
    left, right = min(xs) - _COURTYARD_MM, max(xs) + _COURTYARD_MM
    top, bottom = min(ys) - _COURTYARD_MM, max(ys) + _COURTYARD_MM
    return _moved([(left, top), (right, top), (right, bottom), (left, bottom), (left, top)], origin)


def _drawings(node: List[SExpr], layer: str, origin: Optional[Position] = None) -> List[Path2D]:
    """Return the lines that a board or footprint has on *layer*."""
    paths = [
        _path(shape) for shape in node[1:]
        if isinstance(shape, list) and shape and str(shape[0]).startswith(("gr_", "fp_")) and _text(shape, "layer") == layer
    ]
    return [_moved(path, origin) for path in paths if len(path) > 1]


def _moved(path: Path2D, origin: Optional[Position]) -> Path2D:
    if origin is None:
        return path
    angle = math.radians(origin.angle)
    return [(p.x, p.y) for p in (_turned(origin, x, y, angle) for x, y in path)]


def _path(shape: List[SExpr]) -> Path2D:
    """Return the line of a drawn shape.  Curves become short straight pieces."""
    kind = str(shape[0])[3:]

    def at(tag: str) -> Tuple[float, float]:
        point = _point(shape, tag)
        return point.x, point.y

    if kind == "line":
        return [at("start"), at("end")]
    if kind == "rect":
        (left, top), (right, bottom) = at("start"), at("end")
        return [(left, top), (right, top), (right, bottom), (left, bottom), (left, top)]
    if kind == "circle":
        (x, y), end = at("center"), at("end")
        return _round(x, y, math.dist((x, y), end), 0, 2 * math.pi)
    if kind == "arc":
        return _arc(at("start"), at("mid"), at("end")) if _find(shape, "mid") else []
    if kind in ("poly", "curve"):
        points: Path2D = []
        for node in (_find(shape, "pts") or [])[1:]:
            if isinstance(node, list) and node[:1] == ["xy"] and len(node) > 2:
                points.append((float(node[1]), float(node[2])))
            elif isinstance(node, list) and node[:1] == ["arc"]:
                ends = [_point(node, tag) for tag in ("start", "mid", "end")]
                points += _arc(*((point.x, point.y) for point in ends))
        if kind == "curve" and len(points) == 4:
            steps = [n / 16 for n in range(17)]
            weights = [((1 - s) ** 3, 3 * s * (1 - s) ** 2, 3 * s * s * (1 - s), s ** 3) for s in steps]
            return [
                (sum(w * p[0] for w, p in zip(row, points)), sum(w * p[1] for w, p in zip(row, points))) for row in weights
            ]
        return [*points, points[0]] if points else []
    return []


def _round(x: float, y: float, radius: float, start: float, sweep: float) -> Path2D:
    steps = max(2, math.ceil(abs(sweep) / math.radians(11.25)))
    return [
        (round(x + radius * math.cos(start + sweep * n / steps), 6), round(y + radius * math.sin(start + sweep * n / steps), 6))
        for n in range(steps + 1)
    ]


def _arc(start: Tuple[float, float], mid: Tuple[float, float], end: Tuple[float, float]) -> Path2D:
    """Return the arc through three points."""
    (ax, ay), (bx, by), (cx, cy) = start, mid, end
    across = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(across) < 1e-9:
        return [start, mid, end]
    a, b, c = ax * ax + ay * ay, bx * bx + by * by, cx * cx + cy * cy
    x = (a * (by - cy) + b * (cy - ay) + c * (ay - by)) / across
    y = (a * (cx - bx) + b * (ax - cx) + c * (bx - ax)) / across
    first, middle, last = (math.atan2(py - y, px - x) for px, py in (start, mid, end))
    turn = 2 * math.pi
    sweep = (last - first) % turn
    if (middle - first) % turn > sweep:
        sweep -= turn
    return [start, *_round(x, y, math.dist((x, y), start), first, sweep)[1:-1], end]


def _zone(node: List[SExpr], net: str, origin: Optional[Position] = None) -> PCBZone:
    def corners(polygon: List[SExpr]) -> Path2D:
        return _moved(_path(["gr_poly", *polygon[1:]]), origin)

    zone = PCBZone(
        net=net, name=_text(node, "name"),
        layers=[str(name) for tag in ("layer", "layers") for name in (_find(node, tag) or [])[1:]],
        outline=[corners(polygon) for polygon in _find_all(node, "polygon")],
        forbids=frozenset(
            str(rule[0]) for rule in (_find(node, "keepout") or [])[1:]
            if isinstance(rule, list) and rule[1:] == ["not_allowed"]
        ),
    )
    for polygon in _find_all(node, "filled_polygon"):
        layer = _text(polygon, "layer", default=zone.layers[0] if zone.layers else "")
        zone.filled[layer] = zone.filled.get(layer, 0) + area_of(corners(polygon))
    return zone


def area_of(path: Path2D) -> float:
    """Return the area inside a closed line."""
    return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(path, path[1:]))) / 2


def _stackup(tree: List[SExpr]) -> List[PCBMaterial]:
    found = []
    for node in _find_all(_find(_find(tree, "setup") or [], "stackup") or [], "layer"):
        # A layer between copper can be made of several, one after the other.
        parts: List[List[SExpr]] = [[]]
        for item in node[2:]:
            if item == "addsublayer":
                parts.append([])
            elif isinstance(item, list):
                parts[-1].append(item)
        kind = _text(parts[0], "type")
        for part in parts:
            if thickness := _number(part, "thickness"):
                found.append(PCBMaterial(
                    name=str(node[1]), type=_text(part, "type", default=kind), thickness=thickness,
                    material=_text(part, "material"), epsilon_r=_number(part, "epsilon_r"),
                    loss_tangent=_number(part, "loss_tangent"),
                ))
    return found


def _outline_points(tree: List[SExpr]) -> List[Position]:
    """Return points on the lines that are drawn on Edge.Cuts, enough for how far they reach."""
    found = []
    for shape in tree[1:]:
        if not isinstance(shape, list) or not str(shape[0]).startswith("gr_") or _text(shape, "layer") != "Edge.Cuts":
            continue
        if center := _find(shape, "center"):
            middle, end = _parse_position(["at", *center[1:]]), _point(shape, "end")
            radius = math.hypot(end.x - middle.x, end.y - middle.y)
            found += [Position(middle.x + x * radius, middle.y + y * radius) for x, y in ((-1, 0), (1, 0), (0, -1), (0, 1))]
            continue
        found += [_point(shape, tag) for tag in ("start", "mid", "end") if _find(shape, tag)]
        found += [Position(float(p[1]), float(p[2])) for p in _find_all(_find(shape, "pts") or [], "xy") if len(p) > 2]
    return found


def _placement(node: List[SExpr]) -> Position:
    """Return where a footprint is and how it is turned."""
    transform = _find(node, "transform")  # since KiCad 11
    if not transform:
        return _point(node, "at")
    return Position(
        _number(transform, "translate", 1), _number(transform, "translate", 2), _number(transform, "rotate"),
    )


def _turned(origin: Position, x: float, y: float, angle: float) -> Position:
    """Return a point given from *origin*, turned by *angle* in radians."""
    return Position(
        round(origin.x + x * math.cos(angle) + y * math.sin(angle), 6),
        round(origin.y - x * math.sin(angle) + y * math.cos(angle), 6),
    )


def _pad(node: List[SExpr], origin: Position, net: str) -> PCBPad:
    # The file has pads relative to their footprint, before it is turned.
    at = _point(node, "at")
    place = _turned(origin, at.x, at.y, math.radians(origin.angle))
    shapes = _find(node, "primitives") or []
    points = [
        point for shape in shapes[1:] if isinstance(shape, list) and shape[:1] == ["gr_poly"]
        for point in _find_all(_find(shape, "pts") or [], "xy") if len(point) > 2
    ]
    parts = [str(part) for part in node[1:4] if not isinstance(part, list)] + ["", "", ""]
    return PCBPad(
        number=parts[0], type=parts[1], shape=parts[2], position=Position(place.x, place.y, at.angle),
        width=_number(node, "size", 1), height=_number(node, "size", 2), net=net,
        outline=[_turned(place, float(p[1]), float(p[2]), math.radians(at.angle)) for p in points],
        name=_text(node, "pinfunction"), kind=_text(node, "pintype").partition("+")[0],
    )
