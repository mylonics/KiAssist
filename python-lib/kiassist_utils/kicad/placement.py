"""How good a placement is, as numbers that can be compared before anything is routed.

Two things make a board hard to route: long connections and connections that
cross.  Both can be counted while there is no track yet, by joining the pads of
each net in the shortest way.  The score is only for comparing placements of one
board: it knows nothing about heat, noise or how the board is held.
"""

from __future__ import annotations

import math
import os
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median
from typing import Any, Dict, FrozenSet, List, NamedTuple, Optional, Sequence, Tuple

from ..kicad_parser.models import Position
from ..kicad_parser.pcb import PCBBoard, PCBFootprint, PCBPad
from .boards import board_of
from .circuit import reference_key
from .values import is_ground

__all__ = ["Placement", "compare_placements", "placement_of", "score", "score_of"]

#: A crossing costs a via or two and a detour, so it counts like this many millimetres.
_CROSSING_MM = 50.0

_SHOWN = 8
#: A capacitor this close to the pin it serves is where it belongs.
_CLOSE_MM = 3.0

_FRONT, _BACK = frozenset({"F"}), frozenset({"B"})
_BOTH = _FRONT | _BACK


class _Pin(NamedTuple):
    reference: str
    number: str
    x: float
    y: float
    sides: FrozenSet[str]

    def __str__(self) -> str:
        return f"{self.reference}.{self.number}"


class _Line(NamedTuple):
    """A connection that somebody has to route."""

    net: str
    a: _Pin
    b: _Pin
    length: float


@dataclass
class Placement:
    length_mm: float = 0.0
    crossings: int = 0
    connections: int = 0
    longest: List[_Line] = field(default_factory=list)
    #: ``(how much closer it could be, part, x, y)``, the worst first.
    far_parts: List[Tuple[float, str, float, float]] = field(default_factory=list)
    #: Capacitors that are far from the pin they serve: ``(distance, capacitor, pin, net)``.
    far_capacitors: List[Tuple[float, str, str, str]] = field(default_factory=list)
    #: Parts of which a pad is not on the board.
    outside: List[str] = field(default_factory=list)
    #: Ground and nets with copper areas, which are not counted.
    left_out: List[str] = field(default_factory=list)

    @property
    def score(self) -> float:
        """Lower is better."""
        return round(self.length_mm + _CROSSING_MM * self.crossings, 1)

    def to_dict(self) -> Dict[str, Any]:
        found: Dict[str, Any] = {
            "score": self.score, "length_mm": round(self.length_mm, 1), "crossings": self.crossings,
            "connections": self.connections,
            "longest_connections": [
                {"net": line.net, "from": str(line.a), "to": str(line.b), "mm": round(line.length, 1)} for line in self.longest
            ],
            "parts_far_from_what_they_connect_to": [
                {"reference": name, "mm_to_gain": round(gain, 1), "closer_to": [round(x, 1), round(y, 1)]}
                for gain, name, x, y in self.far_parts
            ],
            "capacitors_far_from_their_pin": [
                {"reference": name, "pin": pin, "net": net, "mm": round(far, 1)} for far, name, pin, net in self.far_capacitors
            ],
            "not_counted": self.left_out,
            "note": f"The score is the length in mm plus {_CROSSING_MM:g} for each crossing. Lower is better. It only "
                    "compares placements of the same board.",
        }
        if self.outside:
            found["not_on_the_board"] = self.outside
        return found


def placement_of(path: str | os.PathLike) -> Placement:
    """Score the board at *path* as it is now, also when it is open in KiCad."""
    from .design import find_design, read_current

    design = find_design(path)
    if not design.is_board:
        design = design.partner()
    return score_of(read_current(design)[design.root.name])


def score_of(content: bytes) -> Placement:
    """Score a board given as the text of its file."""
    return score(board_of(content))


def score(board: PCBBoard) -> Placement:
    nets: Dict[str, List[_Pin]] = defaultdict(list)
    for footprint in board.footprints:
        for pad in footprint.pads:
            if pad.net and not pad.net.startswith("unconnected-("):
                nets[pad.net].append(_pin(footprint, pad))
    poured = {net for net in nets if net in board.poured or is_ground(net)}
    lines = [line for net, pins in sorted(nets.items()) if net not in poured for line in _shortest(net, pins)]
    return Placement(
        length_mm=sum(line.length for line in lines), crossings=_crossings(lines), connections=len(lines),
        longest=sorted(lines, key=lambda line: -line.length)[:_SHOWN],
        far_parts=_far_parts(board, nets, poured), far_capacitors=_far_capacitors(board, nets),
        outside=_outside(board), left_out=sorted(poured),
    )


def compare_placements(before: Placement, after: Placement) -> str:
    """Say in one sentence what a change does to the placement."""
    old, new = round(before.length_mm, 1), round(after.length_mm, 1)
    was, now = before.crossings, after.crossings
    if (old, was) == (new, now):
        return ""
    length = "The connections stay as long as they are" if old == new else (
        f"The connections get {abs(new - old):.4g} mm {'shorter' if new < old else 'longer'} ({old:g} to {new:g})"
    )
    crossing = f"{now} crossings as before" if was == now else (
        f"{abs(now - was)} {'fewer' if now < was else 'more'} crossings ({was} to {now})"
    )
    return f"{length}, with {crossing}."


def describe_placement(placement: Placement) -> str:
    """Say in one sentence how good a placement is that has nothing to be compared with."""
    if not placement.connections:
        return ""
    crossings = f"{placement.crossings} crossing{'' if placement.crossings == 1 else 's'}"
    return f"The connections are {round(placement.length_mm, 1):g} mm long in all, with {crossings}."


def _pin(footprint: PCBFootprint, pad: PCBPad) -> _Pin:
    sides = _BOTH if pad.type == "thru_hole" else _BACK if footprint.layer == "B.Cu" else _FRONT
    return _Pin(footprint.reference, pad.number, pad.position.x, pad.position.y, sides)


def _distance(a: Any, b: Any) -> float:
    return math.hypot(a.x - b.x, a.y - b.y)


def _shortest(net: str, pins: Sequence[_Pin]) -> List[_Line]:
    """Join all *pins* with as little length as possible (Prim)."""
    if len(pins) < 2:
        return []
    near = {number: (_distance(pins[0], pin), 0) for number, pin in enumerate(pins) if number}
    lines = []
    while near:
        number = min(near, key=lambda n: near[n][0])
        length, other = near.pop(number)
        # Pads of one part that lie next to each other need no line, but cost next to nothing.
        lines.append(_Line(net, pins[other], pins[number], length))
        for left, (known, _) in near.items():
            if (new := _distance(pins[number], pins[left])) < known:
                near[left] = (new, number)
    return lines


def _crossings(lines: Sequence[_Line]) -> int:
    """Count the lines of different nets that cross where they cannot pass on two sides."""
    boxes = sorted(
        (min(line.a.x, line.b.x), max(line.a.x, line.b.x), min(line.a.y, line.b.y), max(line.a.y, line.b.y), number)
        for number, line in enumerate(lines)
    )
    found, active = 0, []
    for box in boxes:
        active = [other for other in active if other[1] > box[0]]
        line = lines[box[4]]
        for other in active:
            if other[2] < box[3] and box[2] < other[3]:
                second = lines[other[4]]
                if line.net != second.net and _share_a_side(line, second) and _cross(line, second):
                    found += 1
        active.append(box)
    return found


def _share_a_side(one: _Line, two: _Line) -> bool:
    # A line between a pad on the front and one on the back changes sides anyway.
    a, b = one.a.sides & one.b.sides, two.a.sides & two.b.sides
    return not a or not b or bool(a & b)


def _cross(one: _Line, two: _Line) -> bool:
    def side(a: _Pin, b: _Pin, c: _Pin) -> float:
        return (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x)

    return (
        side(one.a, one.b, two.a) * side(one.a, one.b, two.b) < 0
        and side(two.a, two.b, one.a) * side(two.a, two.b, one.b) < 0
    )


def _far_parts(board: PCBBoard, nets: Dict[str, List[_Pin]], poured: Any) -> List[Tuple[float, str, float, float]]:
    """Find the parts that are far from the pads that they connect to."""
    found = []
    for footprint in board.footprints:
        reach, best, xs, ys = 0.0, 0.0, [], []
        pairs = []
        for pad in footprint.pads:
            others = [pin for pin in nets.get(pad.net, ()) if pin.reference != footprint.reference] if pad.net not in poured else []
            if others:
                nearest = min(others, key=lambda pin: _distance(pin, pad.position))
                pairs.append((pad.position, nearest))
                xs.append(nearest.x - (pad.position.x - footprint.position.x))
                ys.append(nearest.y - (pad.position.y - footprint.position.y))
        if not pairs:
            continue
        x, y = median(xs), median(ys)
        dx, dy = x - footprint.position.x, y - footprint.position.y
        reach = sum(_distance(own, other) for own, other in pairs)
        best = sum(_distance(Position(own.x + dx, own.y + dy), other) for own, other in pairs)
        if reach - best > 5.0:
            found.append((reach - best, footprint.reference, x, y))
    return sorted(found, reverse=True)[:_SHOWN]


def _far_capacitors(board: PCBBoard, nets: Dict[str, List[_Pin]]) -> List[Tuple[float, str, str, str]]:
    """Find the capacitors between a supply and ground that are far from every chip on that supply."""
    chips = {fp.reference for fp in board.footprints if reference_key(fp.reference)[0] == "U"}
    found = []
    for footprint in board.footprints:
        if reference_key(footprint.reference)[0] != "C" or len(footprint.pads) != 2:
            continue
        ground = [pad for pad in footprint.pads if is_ground(pad.net)]
        supply = next((pad for pad in footprint.pads if pad.net and not is_ground(pad.net)), None)
        if len(ground) != 1 or supply is None:
            continue
        pins = [pin for pin in nets[supply.net] if pin.reference in chips]
        if not pins:
            continue
        nearest = min(pins, key=lambda pin: _distance(pin, supply.position))
        if (far := _distance(nearest, supply.position)) > _CLOSE_MM:
            found.append((far, footprint.reference, str(nearest), supply.net))
    return sorted(found, reverse=True)[:_SHOWN]


def _outside(board: PCBBoard) -> List[str]:
    if not board.edge:
        return []
    xs, ys = [point.x for point in board.edge], [point.y for point in board.edge]
    return sorted({
        footprint.reference for footprint in board.footprints for pad in footprint.pads
        if not (min(xs) <= pad.position.x <= max(xs) and min(ys) <= pad.position.y <= max(ys))
    }, key=reference_key)
