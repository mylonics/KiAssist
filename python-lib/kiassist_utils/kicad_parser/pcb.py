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
                pads=[_pad(pad, position, net_of(pad)) for pad in _find_all(node, "pad")],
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
        used: List[Any] = [*(pad for fp in board.footprints for pad in fp.pads), *board.tracks, *board.vias]
        found = {*names.values(), *(item.net for item in used), *(net_of(z) for z in _find_all(tree, "zone"))}
        board.nets = sorted(found - {""})
        return board


def _placement(node: List[SExpr]) -> Position:
    """Return where a footprint is and how it is turned."""
    transform = _find(node, "transform")  # since KiCad 11
    if not transform:
        return _point(node, "at")
    return Position(
        _number(transform, "translate", 1), _number(transform, "translate", 2), _number(transform, "rotate"),
    )


def _pad(node: List[SExpr], origin: Position, net: str) -> PCBPad:
    # The file has pads relative to their footprint, before it is turned.
    at = _point(node, "at")
    angle = math.radians(origin.angle)
    x = origin.x + at.x * math.cos(angle) + at.y * math.sin(angle)
    y = origin.y - at.x * math.sin(angle) + at.y * math.cos(angle)
    parts = [str(part) for part in node[1:4] if not isinstance(part, list)] + ["", "", ""]
    return PCBPad(
        number=parts[0], type=parts[1], shape=parts[2], position=Position(round(x, 6), round(y, 6), at.angle),
        width=_number(node, "size", 1), height=_number(node, "size", 2), net=net,
    )
