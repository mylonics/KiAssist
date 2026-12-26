"""The tracks and vias that belong to a group of parts, because they lead nowhere else.

A chip and its bypass capacitor share a net with half of the board, but the
short track between the two is theirs, and so is a via from a pad into a plane.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Collection, Dict, List, Set, Tuple

from ..kicad_parser.pcb import PCBBoard, PCBPad

Point = Tuple[float, float]


@dataclass(frozen=True)
class _Copper:
    """A piece of copper as a line with round ends.  A via is a line without length."""

    start: Point
    end: Point
    radius: float
    layer: str = ""  #: empty when it is on all of them
    uuid: str = ""

    def touches(self, other: _Copper) -> bool:
        if self.layer and other.layer and self.layer != other.layer:
            return False
        room = self.radius + other.radius
        for axis in (0, 1):  # most are far away, which is quick to see
            if min(self.start[axis], self.end[axis]) - room > max(other.start[axis], other.end[axis]):
                return False
            if min(other.start[axis], other.end[axis]) - room > max(self.start[axis], self.end[axis]):
                return False
        return _distance(self.start, self.end, other.start, other.end) < room


def own_copper(board: PCBBoard, parts: Collection[str]) -> Set[str]:
    """Return the ids of the tracks and vias that touch pads of *parts*, by their ids, and no other pad."""
    own: Dict[str, List[_Copper]] = defaultdict(list)
    others: Dict[str, List[_Copper]] = defaultdict(list)
    for part in board.footprints:
        for pad in part.pads:
            if pad.net:
                (own if part.uuid in parts else others)[pad.net].append(_of_pad(pad))
    copper: Dict[str, List[_Copper]] = defaultdict(list)
    for track in board.tracks:
        copper[track.net].append(_Copper(
            (track.start.x, track.start.y), (track.end.x, track.end.y), track.width / 2, track.layer, track.uuid,
        ))
    for via in board.vias:
        here = via.position.x, via.position.y
        copper[via.net].append(_Copper(here, here, via.size / 2, uuid=via.uuid))
    return {uuid for net, pads in own.items() for uuid in _leading_nowhere_else(pads, others[net], copper[net])}


def _leading_nowhere_else(own: List[_Copper], others: List[_Copper], copper: List[_Copper]) -> Set[str]:
    found: Set[str] = set()
    left, foreign = list(copper), list(others)
    for pad in own:
        # Everything that hangs together with this pad, until it gets to a part that stays.
        piece, reached = [], [pad]
        while reached and not any(item.touches(other) for item in reached for other in foreign):
            near = [any(one.touches(item) for item in reached) for one in left]
            reached = [one for one, is_near in zip(left, near) if is_near]
            left = [one for one, is_near in zip(left, near) if not is_near]
            piece += reached
        if reached:
            foreign += piece  # what was not looked at any more hangs on this
        else:
            found |= {item.uuid for item in piece}
    return found


def _of_pad(pad: PCBPad) -> _Copper:
    long, short = max(pad.width, pad.height), min(pad.width, pad.height)
    angle = math.radians(pad.position.angle + (0 if pad.width >= pad.height else 90))
    # KiCad turns to the left, and y points down.
    x, y = (long - short) / 2 * math.cos(angle), -(long - short) / 2 * math.sin(angle)
    at = pad.position
    return _Copper((at.x - x, at.y - y), (at.x + x, at.y + y), short / 2)


def _distance(a: Point, b: Point, c: Point, d: Point) -> float:
    """Return the distance of the lines from *a* to *b* and from *c* to *d*."""
    def side(p: Point, q: Point, r: Point) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    if side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0:
        return 0.0
    return min(_from_line(a, c, d), _from_line(b, c, d), _from_line(c, a, b), _from_line(d, a, b))


def _from_line(point: Point, start: Point, end: Point) -> float:
    across, down = end[0] - start[0], end[1] - start[1]
    length = across * across + down * down
    along = 0.0 if not length else max(0.0, min(1.0, (
        (point[0] - start[0]) * across + (point[1] - start[1]) * down) / length))
    return math.dist(point, (start[0] + along * across, start[1] + along * down))
