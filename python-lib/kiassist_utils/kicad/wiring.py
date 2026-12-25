"""The wires of a sheet as a graph, to take a pin off without leaving loose ends.

KiCad's editor connects whatever meets in a point.  So a pin comes off when
nothing is left at its point, and what then leads nowhere can go too: the wire
up to the next branch, and a label or a power symbol that only this pin had.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from .geometry import Point

Segment = Tuple[Point, Point]


@dataclass(frozen=True)
class Anchor:
    """Something other than a wire that connects at a point."""

    #: The item to remove to be rid of it.
    id: str
    point: Point
    #: ``"pin"``, ``"power"``, ``"label"``, ``"no_connect"``, or ``"fixed"`` for what stays in any case.
    kind: str
    #: The net a label or a power symbol stands for.
    name: str = ""

    @property
    def stays(self) -> bool:
        """True for what has a use of its own, so that a wire to it is not a loose end."""
        return self.kind in ("pin", "fixed")


class Wiring:
    """What is connected on one sheet.  Changes are only noted here, for the caller to make."""

    def __init__(
        self, wires: Mapping[str, Segment], anchors: Iterable[Anchor], junctions: Optional[Mapping[str, Point]] = None,
    ) -> None:
        self._wires = dict(wires)
        self._junctions = dict(junctions or {})
        self._anchors: Dict[Point, List[Anchor]] = defaultdict(list)
        for anchor in anchors:
            self._anchors[anchor.point].append(anchor)
        #: The pieces of the wires between two points where something meets, with the wire they are of.
        self._pieces: List[Tuple[str, Point, Point]] = []
        self._at: Dict[Point, Set[int]] = defaultdict(set)
        meeting = {*self._anchors, *self._junctions.values(), *(end for wire in self._wires.values() for end in wire)}
        for name, (start, end) in self._wires.items():
            between = [point for point in meeting if on_wire(point, (start, end))]
            path = [start, *sorted(between, key=lambda p: abs(p[0] - start[0]) + abs(p[1] - start[1])), end]
            for a, b in zip(path, path[1:]):
                for point in (a, b):
                    self._at[point].add(len(self._pieces))
                self._pieces.append((name, a, b))
        self._cut: Set[int] = set()
        self._gone: Dict[str, Anchor] = {}
        self._changed: Set[Point] = set()

    # ------------------------------------------------------------- reading

    def at(self, point: Point) -> List[Anchor]:
        """Return what is still connected at *point*, apart from wires."""
        return [anchor for anchor in self._anchors.get(point, ()) if anchor.id not in self._gone]

    def has_wire(self, point: Point) -> bool:
        return bool(self._at.get(point))

    def drawn(self, point: Point) -> List[str]:
        """Return the ids of the wires and junctions that lead away from *point*."""
        places = self._places(point)
        wires = {self._pieces[piece][0] for place in places for piece in self._at.get(place, ())}
        return [*wires, *(name for name, spot in self._junctions.items() if spot in places)]

    def reach(self, point: Point) -> List[Anchor]:
        """Return everything the wires at *point* lead to, with what is at the point itself."""
        return [anchor for place in self._places(point) for anchor in self.at(place)]

    def _places(self, point: Point) -> Set[Point]:
        seen, waiting = {point}, [point]
        while waiting:
            for piece in self._at.get(waiting.pop(), ()):
                for end in self._pieces[piece][1:]:
                    if end not in seen:
                        seen.add(end)
                        waiting.append(end)
        return seen

    # ------------------------------------------------------------ changing

    def take_off(self, point: Point) -> None:
        """Leave nothing at *point* but the pins there."""
        for anchor in self.at(point):
            if not anchor.stays:
                self._drop(anchor)
        for piece in list(self._at.get(point, ())):
            _, a, b = self._pieces[piece]
            self._take(piece)
            self._trim(b if a == point else a)

    def leave(self, anchor_ids: Iterable[str], points: Sequence[Point]) -> None:
        """Take a part away, and what only led to its pins at *points*.

        Wires that went on from one of its pins still do.
        """
        gone = set(anchor_ids)
        for anchor in [anchor for here in self._anchors.values() for anchor in here if anchor.id in gone]:
            self._drop(anchor)
        for point in points:
            self._trim(point)

    def _drop(self, anchor: Anchor) -> None:
        self._gone[anchor.id] = anchor
        self._changed.add(anchor.point)

    def _take(self, piece: int) -> None:
        self._cut.add(piece)
        for end in self._pieces[piece][1:]:
            self._at[end].discard(piece)
            self._changed.add(end)

    def _trim(self, point: Point) -> None:
        """Take away what leads nowhere from *point*."""
        reached = self.reach(point)
        # Two names on one wire make one net of two, also without a pin.
        names = {anchor.name for anchor in reached if anchor.name}
        if not any(anchor.stays for anchor in reached) and len(names) < 2:
            places = self._places(point)
            for anchor in reached:
                self._drop(anchor)
            for piece in {piece for place in places for piece in self._at.get(place, ())}:
                self._take(piece)
            return
        while len(self._at.get(point, ())) == 1 and not self.at(point):
            piece = next(iter(self._at[point]))
            _, a, b = self._pieces[piece]
            self._take(piece)
            point = b if a == point else a

    # -------------------------------------------------------------- result

    @property
    def dropped(self) -> List[Anchor]:
        """The labels, power symbols and marks that go."""
        return list(self._gone.values())

    @property
    def removed(self) -> List[str]:
        """The ids of the wires, junctions and other items to remove."""
        wires = dict.fromkeys(self._pieces[piece][0] for piece in sorted(self._cut))
        idle = [
            name for name, point in self._junctions.items()
            if point in self._changed
            and len(self._at.get(point, ())) + sum(a.kind in ("pin", "power") for a in self.at(point)) < 3
        ]
        return [*wires, *idle, *self._gone]

    @property
    def added(self) -> List[Segment]:
        """The wires that take the place of those that lost a piece."""
        shortened = {self._pieces[piece][0] for piece in self._cut}
        segments: List[Segment] = []
        last = -1
        for number, (name, a, b) in enumerate(self._pieces):
            if name not in shortened or number in self._cut:
                continue
            if last == number - 1 and segments and segments[-1][1] == a and self._pieces[last][0] == name:
                segments[-1] = (segments[-1][0], b)
            else:
                segments.append((a, b))
            last = number
        return segments


def on_wire(point: Point, wire: Segment) -> bool:
    """True when *point* is on *wire* but not at one of its ends."""
    (x1, y1), (x2, y2) = wire
    x, y = point
    if point in wire or (x2 - x1) * (y - y1) != (y2 - y1) * (x - x1):
        return False
    return min(x1, x2) <= x <= max(x1, x2) and min(y1, y2) <= y <= max(y1, y2)
