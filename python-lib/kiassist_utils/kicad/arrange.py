"""Finds places for many parts of a board at once.

A model can say that a capacitor belongs to a pin, but not where thirty parts fit
beside each other: it would have to turn and add up courtyards in its head.  Here
the parts are put onto the free area one after the other, each where its
connections are short.  Then, as often as there is time, a few neighbours are
taken off and put back in another order, and what is better stays.  Three things
come before short connections: connectors are at the edge, each supply pin has a
capacitor next to it, and there is room between the parts for the tracks.

Nothing is changed here.  All lengths are mm, and y points down.
"""

from __future__ import annotations

import math
import random
import time
from typing import Any, Callable, Collection, Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from ..cancellation import Cancelled, is_cancelled
from ..kicad_parser.models import Position
from ..kicad_parser.pcb import PCBBoard, PCBFootprint
from .board_space import _around, _copper, _lines, _parts as _obstacles, _Raster
from .circuit import Circuit, Part, reference_key
from .decoupling import circuit_of_board
from .kinds import is_powered, is_reference, kind_of, listed, protects, supply_pins, value_of
from .session import KiCadError
from .values import is_ground

__all__ = ["Arrangement", "arrange"]

Point = Tuple[float, float]
_Box = Tuple[float, float, float, float]
_At = Tuple[float, float, int, str]  #: the middle of a part, which of its shapes it has there, and at which edge it is

EDGES = ("left", "right", "top", "bottom")
_ANGLES = (0.0, 90.0, 180.0, 270.0)
#: Between the board edge and a part.
_EDGE_MM = 0.5
#: Between two parts, the first that all of them have room with.  The user can give another.
_SPACINGS = (2.0, 1.5, 1.0, 0.6, 0.3, 0.1)
#: More than this is only used when the parts, with their spacing, take no more than this part of the board.
_ENOUGH_MM, _FULL = 1.0, 0.6
#: A smaller spacing has to be this much better.
_TIGHT = 1.2
#: Between a capacitor and the chip that it belongs to.
_BESIDE_MM = 0.1
#: A capacitor counts this many times the way to its pin, and more so beyond what is close.
_AT_PIN = 4.0
_CLOSE_MM, _FAR = 2.5, 15.0
#: The nets of these have to be short for the circuit to work.
_SHORT = {"crystal": 3.0, "inductor": 2.0}
#: What a crossing counts while parts are moved.  In the end it is what :mod:`placement` says.
_CROSSING_MM = 20.0
#: A net with more pins than this is a supply: it is reached from everywhere, so it says little about places.
_MANY_PINS = 14
#: How long to look for something better: so many seconds, and more with many parts.
_SECONDS, _SECONDS_EACH, _SECONDS_MOST = 4.0, 0.06, 20.0
_STARTS = 6
_BEARABLE_MM = 20.0
#: How far from its connections a part is looked a place for, before the whole board.
_NEAR_MM = 9.0


_Window = Tuple[range, range]  #: the columns and the lines of a raster


class Placed(NamedTuple):
    reference: str
    x: float
    y: float
    rotation: float


class Arrangement(NamedTuple):
    places: List[Placed]
    #: ``{"left": ["J1"]}``
    edges: Dict[str, List[str]]
    #: ``(capacitor, pin, mm)``
    capacitors: List[Tuple[str, str, float]]
    spacing: float
    #: Parts without room.
    missing: List[str]


class _Shape(NamedTuple):
    """A part as it lies in one direction, seen from the middle of its courtyard."""

    rotation: float
    origin: Point  #: where the footprint is counted from
    half: Point
    pins: Dict[str, List[Point]]  #: by net, without grounds
    pads: Dict[str, Point]  #: by number
    outward: str  #: the side that a plug comes from, when its pads tell


class _Item:
    """A part that is to be placed."""

    def __init__(self, source: PCBFootprint, kept: Callable[[str], bool]) -> None:
        self.name = source.reference
        self.sides = "FB" if any("thru_hole" in pad.type for pad in source.pads) else source.side
        self.shapes = [_shape(source, angle, kept) for angle in _ANGLES]
        self.nets = tuple(self.shapes[0].pins)
        #: Where it has to be, and if the user said so.
        self.edges: Tuple[str, ...] = ()
        self.told = False
        #: The pin that a capacitor belongs to, and the pad of the capacitor that goes there.
        self.serves: Optional[Tuple[str, str]] = None
        self.supply = ""
        self.at: Optional[_At] = None

    @property
    def shape(self) -> _Shape:
        return self.shapes[self.at[2]]

    @property
    def size(self) -> float:
        return self.shapes[0].half[0] * self.shapes[0].half[1]

    def box(self) -> _Box:
        (x, y, _, _), (w, h) = self.at, self.shape.half
        return x - w, y - h, x + w, y + h

    def points(self, net: str) -> List[Point]:
        x, y, _, _ = self.at
        return [(x + dx, y + dy) for dx, dy in self.shape.pins.get(net, ())]

    def pad(self, number: str) -> Point:
        dx, dy = self.shape.pads[number]
        return self.at[0] + dx, self.at[1] + dy


def _shape(source: PCBFootprint, angle: float, kept: Callable[[str], bool]) -> _Shape:
    lying = source.moved(Position(0, 0, angle), source.layer)
    paths = lying.courtyard.get(lying.side) or []
    if not paths:
        raise KiCadError(f"{source.reference or source.name} has no size: it has no courtyard and no pads.")
    left, top, right, bottom = _around(paths)
    mx, my = (left + right) / 2, (top + bottom) / 2
    pins: Dict[str, List[Point]] = {}
    pads: Dict[str, Tuple[float, Point]] = {}
    for pad in lying.pads:
        point = pad.position.x - mx, pad.position.y - my
        if kept(pad.net):
            pins.setdefault(pad.net, []).append(point)
        if pad.number and pads.get(pad.number, (0.0,))[0] < (area := pad.width * pad.height):
            pads[pad.number] = area, point
    half = (right - left) / 2, (bottom - top) / 2
    return _Shape(angle, (-mx, -my), half, pins, {number: point for number, (_, point) in pads.items()}, _outward(pads.values(), half))


def _outward(pads: Iterable[Tuple[float, Point]], half: Point) -> str:
    """Return where the opening of a connector is: opposite to the side where its pads are, if they are on one."""
    points = [point for _, point in pads]
    if not points:
        return ""
    x, y = (sum(values) / len(points) for values in zip(*points))
    if max(abs(x) / half[0], abs(y) / half[1]) < 0.15:
        return ""
    return ("left" if x > 0 else "right") if abs(x) / half[0] > abs(y) / half[1] else ("top" if y > 0 else "bottom")


# ------------------------------------------------------------- what belongs together


def _pins_of_capacitors(circuit: Circuit, capacitors: Sequence[Part]) -> Dict[str, Tuple[str, str]]:
    """Give each supply pin a capacitor of *capacitors*, the large ones to the regulators."""
    found: Dict[str, Tuple[str, str]] = {}
    chips = [part for part in circuit.parts.values() if is_powered(part) and not protects(part) and not part.dnp]
    supplies: Dict[str, List[Part]] = {}
    for part in capacitors:
        nets = [net for net in part.nets() if not is_reference(circuit, net)]
        if len(part.nets()) == 2 and len(nets) == 1:
            supplies.setdefault(nets[0], []).append(part)
    for net, some in supplies.items():
        wanting: List[Tuple[int, bool, Tuple[str, int, str], str, str]] = []
        for chip in chips:
            makes = [pin for pin in chip.pins if pin.kind == "power_out" and pin.net]
            pins = [pin for pin in (*supply_pins(chip), *makes) if pin.net == net]
            # First one for each chip, then one for each of its other pins.
            wanting += [(turn, not makes, reference_key(chip.reference), chip.reference, pin.number) for turn, pin in enumerate(pins)]
        left = sorted(some, key=lambda part: reference_key(part.reference))
        for _, plain, _, chip, number in sorted(wanting):
            if not left:
                break
            # A regulator gets the largest one, any other chip the smallest.
            sign = 1 if plain else -1
            best = min(left, key=lambda part: sign * (value_of(part) or 0))
            left.remove(best)
            found[best.reference] = chip, number
        # What is left over is for the regulator, or for the first chip.
        if wanting:
            most = min(wanting, key=lambda one: (one[1], one[0], one[2]))
            found.update({part.reference: (most[3], most[4]) for part in left})
    return found


# ---------------------------------------------------------------- the board


class _Table:
    """The board with the parts that lie on it now."""

    def __init__(
        self, board: PCBBoard, items: Sequence[_Item], fixed: Sequence[PCBFootprint], kept: Callable[[str], bool],
        spacing: float, short: Mapping[str, float],
    ) -> None:
        self.items = {item.name: item for item in items}
        self.spacing = spacing
        self.outline = _lines(board.outline)
        self.area = left, top, right, bottom = _around(board.outline)
        self.middle = (left + right) / 2, (top + bottom) / 2
        self.reach = max(right - left, bottom - top) / 2
        self.step = next((step for step in (0.25, 0.5) if self.reach / step <= 120), 1.0)
        still = PCBBoard(footprints=list(fixed), zones=board.zones, tracks=board.tracks, vias=board.vias)
        self._still = {sides: [*_obstacles(still, sides, None), *_copper(still, sides)] for sides in {item.sides for item in items}}
        #: The pins that do not move, by net.
        self.fixed: Dict[str, List[Point]] = {}
        self.fixed_pads: Dict[Tuple[str, str], Point] = {}
        for part in fixed:
            for pad in part.pads:
                point = pad.position.x, pad.position.y
                self.fixed_pads.setdefault((part.reference, pad.number), point)
                if kept(pad.net):
                    self.fixed.setdefault(pad.net, []).append(point)
        self.on: Dict[str, List[_Item]] = {}
        for item in items:
            for net in item.nets:
                self.on.setdefault(net, []).append(item)
        self.pins_on = {
            net: len(self.fixed.get(net, ())) + sum(len(item.shapes[0].pins[net]) for item in some) for net, some in self.on.items()
        }
        #: How much the length of each net counts.
        self.weight = {net: short.get(net, 1.0 if count <= _MANY_PINS else 0.5) for net, count in self.pins_on.items()}
        raster = _Raster(self.middle, self.reach, self.step, (0.0, 0.0))
        self.first = raster.left, raster.top
        self.whole: _Window = range(raster.count), range(raster.count)
        self._empty: Dict[Tuple[Any, ...], _Raster] = {}
        self._at_edge: Dict[Tuple[Any, ...], List[bytes]] = {}
        self._joined: Dict[str, Tuple[List[Point], float, List[Tuple[str, Point, Point]]]] = {}

    # --- what is free

    def _bare(self, half: Point, sides: str, gap: float) -> _Raster:
        """Return the places for a box when only the parts that do not move are there."""
        key = half, sides, gap
        if key not in self._empty:
            raster = _Raster(self.middle, self.reach, self.step, half)
            raster.only(self.outline, _EDGE_MM)
            for one in self._still[sides]:
                raster.area(one.lines, max(one.gap, gap))
            self._empty[key] = raster
        return self._empty[key]

    def _edge_rows(self, half: Point, edge: str) -> List[bytes]:
        """Return the raster with the places free that are next to *edge*, whatever shape the board has."""
        key = half, edge
        if key not in self._at_edge:
            raster = _Raster(self.middle, self.reach, self.step, half)
            raster.only(self.outline, _EDGE_MM)
            rows, count = raster.rows, raster.count
            found = [bytearray(b"\1" * count) for _ in range(count)]
            if edge in ("left", "right"):
                for number, row in enumerate(rows):
                    place = row.find(0) if edge == "left" else row.rfind(0)
                    if place >= 0:
                        found[number][place] = 0
            else:
                order = range(count) if edge == "top" else range(count - 1, -1, -1)
                open_ = set(range(count))
                for number in order:
                    row = rows[number]
                    if hit := [column for column in open_ if not row[column]]:
                        for column in hit:
                            found[number][column] = 0
                        open_.difference_update(hit)
            self._at_edge[key] = [bytes(row) for row in found]
        return self._at_edge[key]

    def free(self, item: _Item, shape: _Shape, window: _Window, edge: str = "") -> List[bytearray]:
        """Return the rows of *window*, with a 0 where *item* fits in this shape as the board is now."""
        beside = item.serves[0] if item.serves else ""
        bare = self._bare(shape.half, item.sides, min(_BESIDE_MM, self.spacing) if beside else self.spacing)
        columns, lines = window
        rows = [bytearray(row[columns.start:columns.stop]) for row in bare.rows[lines.start:lines.stop]]
        if edge:
            for row, mask in zip(rows, self._edge_rows(shape.half, edge)[lines.start:lines.stop]):
                mask = mask[columns.start:columns.stop]
                row[:] = (int.from_bytes(row, "big") | int.from_bytes(mask, "big")).to_bytes(len(row), "big")
        # The window with the part around it.
        left, right = (bare.left + bare.step * column for column in (columns.start, columns.stop))
        top, bottom = (bare.top + bare.step * line for line in (lines.start, lines.stop))
        w, h = shape.half
        for other in self.items.values():
            if other.at is None or other is item or not (other.sides == item.sides or "FB" in (other.sides, item.sides)):
                continue
            # A capacitor may be close to its chip, and to the others there.
            close = other.name == beside or (other.serves and other.serves[0] in (beside, item.name))
            gap = min(_BESIDE_MM, self.spacing) if close else self.spacing
            x1, y1, x2, y2 = other.box()
            across, down = w + gap - 1e-4, h + gap - 1e-4
            if x1 - across > right or x2 + across < left or y1 - down > bottom or y2 + down < top:
                continue
            first = max(0, math.ceil((x1 - across - left) / bare.step - 1e-6))
            last = min(len(columns), math.floor((x2 + across - left) / bare.step + 1e-6) + 1)
            if last > first:
                blocked = b"\1" * (last - first)
                start = max(0, math.ceil((y1 - down - top) / bare.step - 1e-6))
                for row in rows[start:max(start, math.floor((y2 + down - top) / bare.step + 1e-6) + 1)]:
                    row[first:last] = blocked
        return rows

    def _near(self, item: _Item, middles: Tuple[float, float]) -> _Window:
        """Return the part of the raster that is close to *middles*."""
        count = len(self.whole[0])
        ways = []
        for middle, first in zip(middles, self.first):
            here = round((middle - first) / self.step)
            reach = math.ceil((_NEAR_MM + max(item.shapes[0].half)) / self.step)
            ways.append(range(min(count, max(0, here - reach)), max(0, min(count, here + reach + 1))))
        return ways[0], ways[1]

    # --- how good it is

    def target(self, item: _Item) -> Optional[Point]:
        """Return the pin that a capacitor belongs to."""
        if item.serves is None:
            return None
        chip, number = item.serves
        if (other := self.items.get(chip)) is not None:
            return other.pad(number) if other.at else None
        return self.fixed_pads.get(item.serves)

    def points(self, net: str, without: Optional[_Item] = None) -> List[Point]:
        return self.fixed.get(net, []) + [
            point for item in self.on.get(net, ()) if item.at and item is not without for point in item.points(net)
        ]

    def distance(self, item: _Item) -> float:
        """Return how far a capacitor is from its pin."""
        target = self.target(item) if item.at else None
        return math.dist(item.pad(item.supply), target) if target else 0.0

    def worth(self) -> float:
        """Return a number for the whole board that is lower when it is better."""
        length, lines = 0.0, []
        for net, weight in self.weight.items():
            points = self.points(net)
            known = self._joined.get(net)
            if known is None or known[0] != points:
                joined = _joined(points)
                known = self._joined[net] = points, sum(math.dist(a, b) for a, b in joined), [(net, a, b) for a, b in joined]
            length += weight * known[1]
            lines += known[2]
        apart = sum(_apart(self.distance(item)) for item in self.items.values() if item.serves)
        return length + _CROSSING_MM * _crossings(lines) + apart

    # --- putting a part down

    def put(self, item: _Item, chance: random.Random, near: bool = False) -> bool:
        """Put *item* where its connections are shortest.  Returns False when there is no room.

        Args:
            near: Look close to its connections first, which is faster.
        """
        target = self.target(item)
        around: Dict[str, List[Point]] = {net: found for net in item.nets if (found := self.points(net, item))}
        middles = target or self.middle
        if around and target is None:
            boxes = [_box_of(points) for points in around.values()]
            middles = tuple(sum(box[axis] + box[axis + 2] for box in boxes) / 2 / len(boxes) for axis in (0, 1))
        tries = [(self.whole, item.edges or ("",))]
        if near and (around or target) and not item.edges:
            tries.insert(0, (self._near(item, middles), ("",)))
        if item.edges and not item.told:
            tries.append((self.whole, ("",)))  # no room at the edges
        best = next(filter(None, (self._best(item, window, around, target, middles, edges) for window, edges in tries)), None)
        if best is None:
            return False
        exact = []
        for _, at in best[:16]:
            item.at = at
            ways = sum(self.weight[net] * _length(points + item.points(net)) for net, points in around.items())
            exact.append((ways + (_apart(self.distance(item)) if target else 0.0), at))
        exact.sort()
        # Now and then the second best, so that another try finds something else.
        item.at = exact[1 if len(exact) > 1 and chance.random() < 0.2 else 0][1]
        return True

    def _best(
        self, item: _Item, window: _Window, around: Mapping[str, List[Point]], target: Optional[Point], middles: Sequence[float],
        edges: Sequence[str],
    ) -> List[Tuple[float, _At]]:
        """Return the free places in *window* that cost least."""
        found: List[Tuple[float, _At]] = []
        if not (window[0] and window[1]):
            return found
        places = [[first + number * self.step for number in numbers] for first, numbers in zip(self.first, window)]
        boxes = {net: _box_of(points) for net, points in around.items()}
        for number, shape in enumerate(item.shapes):
            ways = []
            for axis in (0, 1):
                # Between places that cost the same, the one that is closer to the others, or to the middle of the board.
                cost = [0.05 * abs(at - middles[axis]) for at in places[axis]]
                for net, box in boxes.items():
                    low, high, weight = box[axis], box[axis + 2], self.weight[net]
                    own = [point[axis] for point in shape.pins[net]]
                    least, most = min(own), max(own)
                    for place, at in enumerate(places[axis]):
                        # How much farther the net reaches with the part there.
                        if at + least < low:
                            cost[place] += weight * (low - at - least)
                        if at + most > high:
                            cost[place] += weight * (at + most - high)
                if target is not None:
                    own_at = shape.pads[item.supply][axis] - target[axis]
                    cost = [so_far + _AT_PIN * abs(at + own_at) for so_far, at in zip(cost, places[axis])]
                ways.append(cost)
            for edge in edges:
                if not edge or _fits_edge(item, shape, edge):
                    found += [
                        (cost, (places[0][column], places[1][line], number, edge))
                        for cost, column, line in _least(self.free(item, shape, window, edge), *ways)
                    ]
        return sorted(found)


def _fits_edge(item: _Item, shape: _Shape, edge: str) -> bool:
    """Say if a part can lie at *edge* like this: with its opening to the outside, else with its long side along it."""
    if any(one.outward for one in item.shapes):
        return shape.outward == edge
    (w, h), upright = shape.half, edge in ("left", "right")
    return h >= w * 0.99 if upright else w >= h * 0.99


def _least(rows: Sequence[bytearray], across: Sequence[float], down: Sequence[float], count: int = 6) -> List[Tuple[float, int, int]]:
    """Return the free columns and lines that cost least, one of each line."""
    columns = sorted(range(len(across)), key=across.__getitem__)
    least = across[columns[0]]
    found: List[Tuple[float, int, int]] = []
    for line in sorted(range(len(down)), key=down.__getitem__):
        if len(found) >= count and down[line] + least >= found[count - 1][0]:
            break
        row = rows[line]
        if row.find(0) >= 0:
            column = next(column for column in columns if not row[column])
            found.append((across[column] + down[line], column, line))
            found.sort()
    return found[:count]


def _box_of(points: Sequence[Point]) -> _Box:
    xs, ys = zip(*points)
    return min(xs), min(ys), max(xs), max(ys)


def _apart(distance: float) -> float:
    """Return what it costs that a capacitor is this far from its pin."""
    return _AT_PIN * distance + _FAR * max(0.0, distance - _CLOSE_MM)


def _joined(points: Sequence[Point]) -> List[Tuple[Point, Point]]:
    """Return the lines that join all *points* in the shortest way."""
    if len(points) < 2:
        return []
    near = {number: (math.dist(points[0], points[number]), 0) for number in range(1, len(points))}
    lines = []
    while near:
        number = min(near, key=near.__getitem__)
        _, other = near.pop(number)
        lines.append((points[other], points[number]))
        for one, (far, _) in near.items():
            if (new := math.dist(points[number], points[one])) < far:
                near[one] = new, number
    return lines


def _length(points: Sequence[Point]) -> float:
    return math.dist(*points) if len(points) == 2 else sum(math.dist(a, b) for a, b in _joined(points))


def _crossings(lines: Sequence[Tuple[str, Point, Point]]) -> int:
    """Count how often lines of different nets cross."""
    boxes = sorted(
        (min(a[0], b[0]), max(a[0], b[0]), min(a[1], b[1]), max(a[1], b[1]), net, a, b) for net, a, b in lines
    )
    found, active = 0, []
    for box in boxes:
        left, _, top, bottom, net, (ax, ay), (bx, by) = box
        active = [other for other in active if other[1] > left]
        for _, _, above, below, other, (cx, cy), (dx, dy) in active:
            if (
                above < bottom and top < below and net != other
                and ((bx - ax) * (cy - ay) - (by - ay) * (cx - ax)) * ((bx - ax) * (dy - ay) - (by - ay) * (dx - ax)) < 0
                and ((dx - cx) * (ay - cy) - (dy - cy) * (ax - cx)) * ((dx - cx) * (by - cy) - (dy - cy) * (bx - cx)) < 0
            ):
                found += 1
        active.append(box)
    return found


# ------------------------------------------------------------------ arranging


def _in_order(table: _Table, items: Iterable[_Item], chance: random.Random, first: Collection[str] = ()) -> List[_Item]:
    """Return *items* so that each comes after those that it is connected to most, and capacitors after their chip.

    Args:
        first: Parts that had no room the last time.
    """
    left = [item for item in items if not item.serves]
    after: Dict[str, List[_Item]] = {}
    for item in items:
        if item.serves:
            after.setdefault(item.serves[0], []).append(item)
    there = {net for net in table.on if table.points(net)}
    weight = {item.name: 0.5 + chance.random() for item in left}
    order: List[_Item] = [item for name in list(after) if name not in {one.name for one in left} for item in after.pop(name)]
    while left:
        def rank(item: _Item) -> Tuple[bool, bool, float]:
            tied = sum(1 / table.pins_on[net] for net in item.nets if net in there)
            # Large parts first, then the small ones in between.
            return item.name in first, len(item.shapes[0].pads) > 2, (tied * 4 + item.size ** 0.5 / 4) * weight[item.name]

        item = max(left, key=rank)
        left.remove(item)
        order += [item, *after.get(item.name, ())]
        there.update(item.nets)
    return order


def _lay_out(table: _Table, chance: random.Random, first: Collection[str] = ()) -> List[_Item]:
    """Put all parts down.  Returns those without room."""
    left_over = []
    for item in _in_order(table, table.items.values(), chance, first):
        if is_cancelled():
            raise Cancelled("Stopped by the user.")
        if not table.put(item, chance):
            left_over.append(item)
    return left_over


def _improve(table: _Table, chance: random.Random, until: float, most: int) -> float:
    """Take a few neighbours off and put them back in another order, and keep what is better.  Returns how good it is."""
    items = [item for item in table.items.values() if item.at]
    now = least = table.worth()
    best, begin = [item.at for item in items], time.monotonic()
    for number in range(most if items else 0):
        gone = max(number / most, (time.monotonic() - begin) / max(until - begin, 1e-6))
        if gone >= 1:
            break
        # At first something a little worse is taken too, or it would be stuck where one step does not help.
        bearable = _BEARABLE_MM * (1 - gone) ** 2 * -math.log(1 - chance.random())
        if is_cancelled():
            raise Cancelled("Stopped by the user.")
        first = chance.choice(items)
        nets, here = set(first.nets), first.at[:2]

        def far(item: _Item) -> float:
            return math.dist(item.at[:2], here) * (0.7 + chance.random()) * (1.0 if nets.isdisjoint(item.nets) else 0.5)

        off = [first, *sorted((item for item in items if item is not first), key=far)[:chance.randint(0, 5)]]
        names = {item.name for item in off}
        # A capacitor goes where its chip goes.
        off += [item for item in items if item.serves and item.serves[0] in names and item.name not in names]
        before = [(item, item.at) for item in off]
        for item in off:
            item.at = None
        chance.shuffle(off)
        near = chance.random() < 0.8
        if all(table.put(item, chance, near) for item in _in_order(table, off, chance)) and (new := table.worth()) <= now + bearable:
            now = new
            if now < least:
                least, best = now, [item.at for item in items]
        else:
            _put_back(*zip(*before))
    _put_back(items, best)
    return least


class _Start(NamedTuple):
    left_over: float  #: how large the parts without room are together
    worth: float
    number: int
    table: _Table
    places: List[Optional[_At]]


def arrange(
    board: PCBBoard, references: Sequence[str], edges: Optional[Mapping[str, str]] = None, spacing: Optional[float] = None,
) -> Arrangement:
    """Find places on *board* for the parts *references*.  The others stay where they are.

    Args:
        edges:   The edge for a part, by reference, ``"any"`` for one of the four, or ``"inside"`` for a connector that
                 need not be at one.  Without, connectors go to the edge that is best for their connections.
        spacing: Room between the courtyards of two parts.  Without, as much of 2 mm as there is room for.
    """
    if not board.outline:
        raise KiCadError("The board has no outline, so there is no area to place parts on. Draw it first with add_outline.")
    left, top, right, bottom = _around(board.outline)
    size = (right - left) * (bottom - top)
    names, circuit = set(references), circuit_of_board(board)
    planes = {zone.net for zone in board.zones if zone.net and zone.outline and _size(_around(zone.outline)) > 0.2 * size}

    def kept(net: str) -> bool:
        return bool(net) and not net.startswith("unconnected-(") and not is_ground(net) and net not in planes

    def on_the_board(part: PCBFootprint) -> bool:
        box = _around(part.courtyard.get(part.side) or [[(part.position.x, part.position.y)]])
        return box[0] < right and box[2] > left and box[1] < bottom and box[3] > top

    items = [_Item(part, kept) for part in board.footprints if part.reference in names]
    fixed = [part for part in board.footprints if part.reference not in names and on_the_board(part)]
    parts, there = circuit.parts, names | {part.reference for part in fixed}
    _say_where(items, parts, edges or {}, _pins_of_capacitors(circuit, [
        part for name, part in parts.items() if name in there and kind_of(part) == "capacitor" and not part.dnp
    ]))
    short = {net: weight for part in parts.values() if (weight := _SHORT.get(kind_of(part))) for net in part.nets()}

    begin, seconds = time.monotonic(), min(_SECONDS_MOST, _SECONDS + _SECONDS_EACH * len(items))
    starts: List[_Start] = []
    enough = False
    for gap in _usual_spacings(items, fixed, size) if spacing is None else (spacing,):
        table, since, fits = _Table(board, items, fixed, kept, gap, short), time.monotonic(), False
        hard: Dict[str, None] = {}
        for number in range(_STARTS):
            _put_back(items, [None] * len(items))
            missing = _lay_out(table, random.Random(number), hard)
            # What had no room goes first the next time.
            hard = {**hard, **{item.serves[0] if item.serves else item.name: None for item in missing}} if missing else {}
            starts.append(_Start(sum(item.size for item in missing), table.worth(), number, table, [item.at for item in items]))
            fits |= not missing
            if number and time.monotonic() - since > (0.15 if fits else 0.05) * seconds:
                break
        if enough or (fits and gap > _ENOUGH_MM) or time.monotonic() - begin > 2 * seconds:
            break
        enough = fits  # and the next smaller spacing, which can be a lot better on a full board
    least = min(start.left_over for start in starts)
    starts = sorted((start for start in starts if start.left_over == least), key=lambda start: start.worth)[:_STARTS + 2]
    roomy = max(start.table.spacing for start in starts)

    # Each start is made a little better, and the best of them as good as there is time for.
    begin, tried = time.monotonic(), []
    for number, start in enumerate(starts, start=1):
        _put_back(items, start.places)
        worth = _improve(start.table, random.Random(start.number), begin + seconds * 0.4 * number / len(starts), 40)
        tried.append(start._replace(worth=worth * (1 if start.table.spacing == roomy else _TIGHT), places=[item.at for item in items]))
    best = min(tried, key=lambda start: start.worth)
    chance = random.Random(best.number)
    _put_back(items, best.places)
    _improve(best.table, chance, begin + seconds, 100 * len(items))
    for item in items:
        if item.at is None:
            best.table.put(item, chance)
    return _described(best.table)


def _say_where(
    items: Sequence[_Item], parts: Mapping[str, Part], edges: Mapping[str, str], capacitors: Mapping[str, Tuple[str, str]],
) -> None:
    """Set for each part if it belongs to an edge or to the pin of a chip."""
    if unknown := sorted(edges.keys() - {item.name for item in items}, key=reference_key):
        raise KiCadError(f"edges names {listed(unknown)}, which is not one of the parts to arrange.")
    for item in items:
        part, edge = parts[item.name], str(edges.get(item.name, ""))
        if edge not in ("", "any", "inside", *EDGES):
            raise KiCadError(f"The edge for {item.name} is one of {', '.join(EDGES)}, any or inside, not {edge!r}.")
        item.told = bool(edge)
        edge = edge or ("any" if kind_of(part) == "connector" else "inside")
        item.edges = {"any": EDGES, "inside": ()}.get(edge, (edge,))
        if item.name in capacitors and not item.edges:
            item.serves = chip, number = capacitors[item.name]
            nets = {pin.net for pin in parts[chip].pins if pin.number == number}
            item.supply = next(pin.number for pin in part.pins if pin.net in nets)


def _usual_spacings(items: Sequence[_Item], fixed: Sequence[PCBFootprint], size: float) -> List[float]:
    """Return what to try, the largest first, on a board of *size* mm²."""
    halves = [item.shapes[0].half for item in items]
    for part in fixed:
        if paths := part.courtyard.get(part.side):
            left, top, right, bottom = _around(paths)
            halves.append(((right - left) / 2, (bottom - top) / 2))
    return [
        gap for gap in _SPACINGS if gap <= _ENOUGH_MM or sum((2 * w + gap) * (2 * h + gap) for w, h in halves) <= _FULL * size
    ]


def _put_back(items: Sequence[_Item], places: Sequence[Optional[_At]]) -> None:
    for item, at in zip(items, places):
        item.at = at


def _size(box: _Box) -> float:
    return (box[2] - box[0]) * (box[3] - box[1])


def _described(table: _Table) -> Arrangement:
    found = Arrangement([], {}, [], table.spacing, [])
    for item in sorted(table.items.values(), key=lambda item: reference_key(item.name)):
        if item.at is None:
            found.missing.append(item.name)
            continue
        (x, y, _, edge), shape = item.at, item.shape
        found.places.append(Placed(item.name, round(x + shape.origin[0], 3), round(y + shape.origin[1], 3), shape.rotation))
        if edge:
            found.edges.setdefault(edge, []).append(item.name)
        if item.serves and table.target(item):
            found.capacitors.append((item.name, ".".join(item.serves), round(table.distance(item), 1)))
    return found
