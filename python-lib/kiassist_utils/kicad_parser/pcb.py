"""Reads KiCad boards (.kicad_pcb).

Boards are only read here.  Changes go through
:mod:`kiassist_utils.kicad.drafts`, which lets KiCad write its own files.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .models import Position
from .sexpr import SExpr, parse
from ._helpers import _find, _find_all, _parse_position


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

    @classmethod
    def load(cls, path: str | os.PathLike) -> "PCBBoard":
        """Read the board at *path*.

        Raises:
            FileNotFoundError: If *path* does not exist.
            ValueError: If the file is not a KiCad board.
        """
        tree = parse(Path(path).read_text(encoding="utf-8"))
        if not tree or tree[0] != "kicad_pcb":
            raise ValueError("Not a valid KiCad PCB file (expected 'kicad_pcb' root tag)")
        return cls._from_tree(tree)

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
            properties = {str(p[1]): str(p[2]) for p in _find_all(node, "property") if len(p) > 2}
            position = _placement(node)
            board.footprints.append(PCBFootprint(
                name=str(node[1]) if len(node) > 1 else "",
                reference=properties.get("Reference", ""), value=properties.get("Value", ""),
                layer=_text(node, "layer", default="F.Cu"), position=position, uuid=_text(node, "uuid"),
                pads=[_pad(pad, position, net_of(pad)) for pad in _find_all(node, "pad")], properties=properties,
            ))
        for node in [*_find_all(tree, "segment"), *_find_all(tree, "arc")]:
            board.tracks.append(PCBTrack(
                start=_point(node, "start"), end=_point(node, "end"), width=_number(node, "width", default=0.25),
                layer=_text(node, "layer", default="F.Cu"), net=net_of(node), uuid=_text(node, "uuid"),
            ))
        for node in _find_all(tree, "via"):
            board.vias.append(PCBVia(
                position=_point(node, "at"), size=_number(node, "size", default=1.6),
                drill=_number(node, "drill", default=0.8), layer_from=_text(node, "layers", 1, "F.Cu"),
                layer_to=_text(node, "layers", 2, "B.Cu"), net=net_of(node), uuid=_text(node, "uuid"),
            ))
        zones = [node for node in _find_all(tree, "zone") if not _find(node, "keepout")]
        board.poured = sorted({net_of(node) for node in zones} - {""})
        board.edge = _outline_points(tree)
        used: List[Any] = [*(pad for fp in board.footprints for pad in fp.pads), *board.tracks, *board.vias]
        found = {*names.values(), *(item.net for item in used), *(net_of(z) for z in _find_all(tree, "zone"))}
        board.nets = sorted(found - {""})
        return board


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
    )
