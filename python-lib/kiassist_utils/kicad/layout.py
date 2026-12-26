"""Draws a group of connected parts the way an engineer would.

The part with most pins comes first and stays upright.  Wires leave its sides,
and the parts with two pins hang on them: down when they lead to ground, up
when they lead to a supply, in line when they are in the signal path.  What is
left is placed close to what it connects to.  Short wires join the rest, and
labels do where a wire would be long.

This only works out places and does not talk to KiCad.  Lengths are
nanometres, and y points down.
"""

from __future__ import annotations

import heapq
import re
from dataclasses import dataclass, field, replace
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .geometry import GRID, Box, Pin, Point, label_box, text_width, turned

#: Parts stand on every second grid line, as in KiCad's own libraries.
_STEP = 2 * GRID
#: How many steps a wire may go out to find room for the next part.
_REACH = 26
#: The least width of a row of parts, about 100 mm.
_ROW = 40 * _STEP
_LINE = GRID * 3 // 2  #: from one line of text to the next
_LETTERS = int(GRID * 1.3)  #: height of a line of text

_UP, _DOWN = -1, 1

#: What stands in the way of a current rather than between it and a supply.
_IN_LINE = ("L", "FB", "F")

#: What a wire costs, in grid steps, when the router looks for the best one.
_BEND, _CROSSING, _NEAR_A_PIN = 4, 12, 2
_SHORT_WIRE, _LONG_WIRE = 45, 150

Wire = Tuple[Point, Point, int]
#: Points and wires that are connected.
_Piece = Tuple[Sequence[Point], Sequence[Wire]]


@dataclass(frozen=True)
class Shape:
    """What a symbol looks like around its origin."""

    pins: Tuple[Pin, ...]
    body: Box  #: what is drawn, without pins and texts
    numbered: bool = False  #: shows the numbers of its pins

    def turned(self, turns: int, mirror: str = "") -> "Shape":
        flip = mirror == "x", mirror == "y"
        corners = ((self.body.left, self.body.top), (self.body.right, self.body.bottom))
        return Shape(
            tuple(
                replace(pin, position=turned(pin.position, turns, *flip), outward=turned(pin.outward, turns, *flip))
                for pin in self.pins
            ),
            Box.around(turned(corner, turns, *flip) for corner in corners), self.numbered,
        )


@dataclass
class BlockPart:
    """A part to place."""

    key: str
    shape: Shape
    prefix: str = "U"
    texts: Tuple[str, ...] = ()  #: what is written next to it, such as reference and value
    turns: Optional[int] = None  #: quarter turns, when they are given
    mirror: str = ""


@dataclass
class BlockNet:
    """Pins to connect, as ``(part, pin number)``."""

    name: str = ""  #: empty when it only matters inside the block
    kind: str = "signal"  #: ``"supply"``, ``"ground"`` or ``"signal"``
    pins: List[Tuple[str, str]] = field(default_factory=list)
    #: The area of its power symbol around the pin, when it has one.
    symbol: Optional[Box] = None
    label: str = "local"  #: the kind of label it gets otherwise


@dataclass(frozen=True)
class TextPlace:
    """Where a level text goes: the middle of its line, at its *align* end."""

    x: int
    y: int
    align: str = "left"

    def box(self, text: str) -> Box:
        width = text_width(text)
        left = {"left": self.x, "right": self.x - width}.get(self.align, self.x - width // 2)
        return Box(left, self.y - _LETTERS // 2, left + width, self.y + _LETTERS // 2)

    def moved(self, dx: int, dy: int) -> "TextPlace":
        return TextPlace(self.x + dx, self.y + dy, self.align)


@dataclass
class Place:
    """Where a part goes."""

    x: int
    y: int
    turns: int
    mirror: str = ""
    texts: Tuple[TextPlace, ...] = ()


@dataclass
class Arrangement:
    """A finished drawing."""

    places: Dict[str, Place]
    wires: List[Wire]
    #: Power symbols: net, position, quarter turns.
    symbols: List[Tuple[int, Point, int]]
    #: Labels: net, position, direction as in kiapi's SchematicLabelSpinStyle.
    labels: List[Tuple[int, Point, int]]
    names: List[str]  #: of every net, made up where a label needs one
    box: Box


class NoRoom(Exception):
    """The parts cannot be arranged."""


@dataclass(frozen=True)
class _Style:
    """How much room a drawing leaves for names."""

    gap: int = 5  #: steps between parts with many pins
    #: How many named signals on one side of a part may carry parts.  More of
    #: them get a label there, and the parts stand in rows below.
    most_hung: int = 3
    grounds_first: bool = False  #: other parts keep clear of the ground symbols at a part
    #: The symbol of a supply comes before the parts on the pins below, as with a PWR_FLAG on each pin of a connector.
    supplies_first: bool = False


#: Tried in this order until every name has a free place.
_STYLES = tuple(
    _Style(gap, most_hung, *first)
    for most_hung, *first in ((3, False), (3, True), (0, True), (3, False, True)) for gap in (5, 10)
)


def arrange(parts: Sequence[BlockPart], nets: Sequence[BlockNet]) -> Arrangement:
    """Work out where *parts* and the wires between them go."""
    best: Optional[Tuple[int, Arrangement]] = None
    problem: Optional[NoRoom] = None
    for style in _STYLES:
        drawing = _Drawing(parts, nets, style)
        try:
            found = drawing.draw()
        except NoRoom as exc:
            problem = problem or exc
            continue
        if best is None or drawing.crowded < best[0]:
            best = drawing.crowded, found
        if not drawing.crowded:
            break
    if best is None:
        raise problem or NoRoom("There is nothing to draw.")
    return best[1]


# ------------------------------------------------------------------ pieces


@dataclass
class _Chain:
    """Two-pin parts in a row, each with the net after it."""

    parts: List[Tuple[str, Optional[int]]]
    way: int = 0  #: ``_DOWN`` to ground, ``_UP`` to a supply, 0 to neither


@dataclass
class _Lane:
    """A level wire that parts hang on."""

    net: int
    x: int
    y: int
    way: int  #: 1 when it runs to the right, -1 to the left
    hung: List[int] = field(default_factory=list)  #: which way the parts at its end hang
    bare: bool = False  #: nothing is at its start yet
    ends_named: bool = False


@dataclass
class _Column:
    """Parts of a chain in their places, not drawn yet."""

    places: List[Tuple[str, Place, Shape]] = field(default_factory=list)
    solids: List[Box] = field(default_factory=list)
    wires: List[Wire] = field(default_factory=list)
    nodes: List[Tuple[int, Point]] = field(default_factory=list)
    end: Tuple[Optional[int], Point] = (None, (0, 0))


def beside(body: Box, count: int, align: str = "left") -> Tuple[TextPlace, ...]:
    """Return places for *count* lines of text next to an upright part."""
    x = body.right + GRID * 3 // 4 if align == "left" else body.left - GRID * 3 // 4
    middle = (body.top + body.bottom) // 2
    return tuple(TextPlace(x, middle + (2 * n - count + 1) * _LINE // 2, align) for n in range(count))


def above(body: Box, count: int) -> Tuple[TextPlace, ...]:
    """Return places for *count* lines of text over a part that lies on its side."""
    x = (body.left + body.right) // 2
    return tuple(TextPlace(x, body.top - GRID - (count - 1 - n) * _LINE, "center") for n in range(count))


def text_choices(body: Box, count: int) -> List[Tuple[TextPlace, ...]]:
    """Return places around a part for *count* lines of text, the usual ones first."""
    below = tuple(replace(spot, y=body.top + body.bottom - spot.y) for spot in reversed(above(body, count)))
    return [beside(body, count), above(body, count), beside(body, count, "right"), below]


def _number_area(number: str, end: Point, root: Point) -> Box:
    """Return the area of a pin number: over a level pin, left of an upright one."""
    x, y = (end[0] + root[0]) // 2, (end[1] + root[1]) // 2
    half = min(text_width(number), abs(end[0] - root[0]) + abs(end[1] - root[1])) // 2
    if end[1] == root[1]:
        return Box(x - half, y - GRID * 5 // 4, x + half, y - GRID // 5)
    return Box(x - GRID * 5 // 4, y - half, x - GRID // 5, y + half)


def _on_wire(point: Point, a: Point, b: Point) -> bool:
    return min(a[0], b[0]) <= point[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= point[1] <= max(a[1], b[1])


# ----------------------------------------------------------------- drawing


class _Drawing:
    def __init__(self, parts: Sequence[BlockPart], nets: Sequence[BlockNet], style: _Style = _Style()) -> None:
        self.style = style
        self.crowded = 0  #: names that lie on something, because no place was free
        self.parts = {part.key: part for part in parts}
        self.nets = list(nets)
        self.names = [net.name for net in nets]
        self.net_of = {pin: number for number, net in enumerate(nets) for pin in net.pins}
        #: The connected pins of each part, once per place.
        self.ends: Dict[str, List[Tuple[Pin, Optional[int]]]] = {}
        for part in parts:
            places: Dict[Point, Tuple[Pin, Optional[int]]] = {}
            for pin in part.shape.pins:
                net = self.net_of.get((part.key, pin.number))
                if pin.position not in places or places[pin.position][1] is None:
                    places[pin.position] = pin, net
            self.ends[part.key] = list(places.values())
        self.waiting = list(self.parts)

        self.places: Dict[str, Place] = {}
        self.solids: List[Box] = []
        self.wires: List[Wire] = []
        self.stems: List[Wire] = []  #: the lines of the pins
        self.pins: Dict[Point, Tuple[Optional[int], Point]] = {}  #: net and outward direction by place
        #: Pins of PWR_FLAG.  ERC wants a wire between those and a power symbol.
        self.flags: Set[Point] = set()
        self.symbols: List[Tuple[int, Point, int]] = []
        self.labels: List[Tuple[int, Point, int]] = []
        self.named: Set[Tuple[int, Point]] = set()  #: where a net has its symbol or label
        #: Height of the wire below or above a part that a net runs on.
        self.levels: Dict[int, int] = {}
        self.top = 0  #: where groups beside the main part begin
        self.limits: Tuple[int, int] = (0, 0)  #: how far the main part reaches up and down
        self.failed: Set[Tuple[int, str]] = set()

    def draw(self) -> Arrangement:
        big = [key for key in self.parts if self._is_big(key)]
        for key in sorted(big, key=lambda k: -len(self.ends[k]))[:1]:
            self._place_big(key, (0, 0))
        for key in big:
            if key in self.waiting:
                self._place_big(key)
        for number, net in enumerate(self.nets):
            if net.kind == "supply":
                self._bank(number)
        for kind in ("signal", "supply", "ground"):
            for number, net in enumerate(self.nets):
                if net.kind == kind:
                    self._loose(number)
        self._rows()
        self._leftovers()
        for number in range(len(self.nets)):
            self._join(number)
        return Arrangement(self.places, self.wires, self.symbols, self.labels, self.names, self._extent())

    def _is_big(self, key: str) -> bool:
        """True for a part that others are drawn around.  A connector always is."""
        return len(self.ends[key]) > 2 or self.parts[key].prefix == "J"

    def _extent(self) -> Box:
        points = [corner for box in self.solids for corner in ((box.left, box.top), (box.right, box.bottom))]
        points += [end for wire in (*self.wires, *self.stems) for end in wire[:2]]
        return Box.around(points or [(0, 0)])

    # ------------------------------------------------------------- room

    def _free(self, box: Box, margin: int = GRID // 4) -> bool:
        wide = box.grown(margin)
        return (
            not any(wide.overlaps(solid) for solid in self.solids)
            and not any(box.overlaps(Box.around((a, b))) for a, b, _ in (*self.wires, *self.stems))
            and not any(box.overlaps(Box(x, y, x, y)) for x, y in self.pins)
        )

    def _covers(self, box: Box, net: int) -> bool:
        """True when a name of *net* in *box* is hard to read.

        The box around a symbol is larger than what is drawn, so its edge does
        not count: the arrows of an LED reach past its pin, for example.
        """
        shared = (box.common(solid) for solid in self.solids if box.overlaps(solid))
        return self._touches_line(box, net) or any(
            min(area.right - area.left, area.bottom - area.top) > GRID * 2 // 3 for area in shared
        )

    def _touches_line(self, box: Box, net: int) -> bool:
        """True when a line of another net is on *box* or so close that it looks connected."""
        wide = box.grown(GRID // 3)
        return any(
            wide.overlaps(Box.around((a, b)).grown(1)) for a, b, other in (*self.wires, *self.stems) if other != net
        )

    def _clear(self, a: Point, b: Point, net: Optional[int]) -> bool:
        """True when a wire of *net* from *a* to *b* touches nothing else."""
        line = Box.around((a, b))
        return (
            not any(line.overlaps(solid) for solid in self.solids)
            and not any(
                other != net and Box.around((c, d)).grown(1).overlaps(line.grown(1))
                for c, d, other in (*self.wires, *self.stems)
            )
            and not any(
                (other != net or other is None) and _on_wire(point, a, b) for point, (other, _) in self.pins.items()
            )
        )

    def _pins_clear(self, key: str, place: Place, shape: Shape) -> bool:
        """True when no pin of a part would touch another net."""
        body = shape.body.moved(place.x, place.y)
        for pin in shape.pins:
            end = place.x + pin.position[0], place.y + pin.position[1]
            if not self._clear(end, self._root(end, pin, body), self.net_of.get((key, pin.number))):
                return False
        return True

    def _wire(self, a: Point, b: Point, net: int) -> None:
        if a != b:
            self.wires.append((a, b, net))

    def _put(self, key: str, place: Place, shape: Shape) -> None:
        """Draw a part."""
        self.places[key] = place
        self.waiting.remove(key)
        body = shape.body.moved(place.x, place.y)
        self.solids.append(body)
        self.solids += [spot.box(text) for spot, text in zip(place.texts, self.parts[key].texts)]
        for pin in shape.pins:
            end = place.x + pin.position[0], place.y + pin.position[1]
            net = self.net_of.get((key, pin.number))
            if end in self.pins and net is None:
                continue
            self.pins[end] = net, pin.outward
            if self.parts[key].prefix.startswith("#"):
                self.flags.add(end)
            root = self._root(end, pin, body)
            self.stems.append((end, root, net if net is not None else -1))
            if shape.numbered and root != end:
                self.solids.append(_number_area(pin.number, end, root))

    @staticmethod
    def _root(end: Point, pin: Pin, body: Box) -> Point:
        """Return where a pin meets the body of its part."""
        dx, dy = pin.outward
        if dx:
            edge = body.right if dx > 0 else body.left
            return (edge if (end[0] - edge) * dx > 0 else end[0]), end[1]
        edge = body.bottom if dy > 0 else body.top
        return end[0], (edge if (end[1] - edge) * dy > 0 else end[1])

    # -------------------------------------------------- names of the nets

    def _symbol_area(self, net: int, point: Point, way: int) -> Tuple[Box, int]:
        """Return the area and turns of a power symbol that points *way*."""
        area = self.nets[net].symbol
        assert area is not None
        own = _DOWN if area.bottom > -area.top else _UP
        if own == way:
            return area.moved(*point), 0
        return Box(-area.right, -area.bottom, -area.left, -area.top).moved(*point), 2

    def _add_symbol(self, net: int, point: Point, way: int) -> None:
        area, turns = self._symbol_area(net, point, way)
        self.solids.append(area)
        self.symbols.append((net, point, turns))
        self.named.add((net, point))

    def _label_area(self, net: int, point: Point, spin: int) -> Box:
        return label_box(self.nets[net].label, self.names[net], point, spin)

    def _add_label(self, net: int, point: Point, spin: int) -> None:
        self.solids.append(self._label_area(net, point, spin))
        self.labels.append((net, point, spin))
        self.named.add((net, point))

    def _name_area(self, net: int, point: Point, way: int) -> Box:
        """Return the area of the symbol or label of *net* at an upright end."""
        if self.nets[net].symbol is not None:
            return self._symbol_area(net, point, way)[0]
        return self._label_area(net, point, 2 if way == _UP else 4)

    def _natural_way(self, net: int) -> int:
        return _DOWN if self.nets[net].kind == "ground" else _UP

    def _finish_upright(self, net: int, point: Point, way: int) -> None:
        """Name *net* at the end of an upright pin, further out when it is crowded."""
        has_symbol = self.nets[net].symbol is not None
        if not has_symbol and not self.names[net]:
            return
        for step in range(1 if point in self.flags else 0, _REACH):
            end = point[0], point[1] + way * step * _STEP
            if self._clear(point, end, net) and self._free(self._name_area(net, end, way), 0):
                break
        else:
            end = point
            self.crowded += self._covers(self._name_area(net, end, way), net)
        self._wire(point, end, net)
        if has_symbol:
            self._add_symbol(net, end, way)
        else:
            self._add_label(net, end, 2 if way == _UP else 4)

    # ------------------------------------------------------------ chains

    def _two_pinned(self, net: int) -> List[Tuple[str, Optional[int]]]:
        """Return the waiting parts with two pins on *net*, and their other net."""
        found = []
        for key in self.waiting:
            ends = self.ends[key]
            if len(ends) == 2 and not self._is_big(key) and (ends[0][1] == net) != (ends[1][1] == net):
                found.append((key, ends[1][1] if ends[0][1] == net else ends[0][1]))
        return found

    def _chain(self, net: int, key: str, far: Optional[int], seen: Tuple[str, ...] = ()) -> _Chain:
        """Follow the parts from *net* through *key* to a supply or ground."""
        chain = _Chain([(key, far)])
        if far is None or far == net:
            return chain
        prefix, kind = self.parts[key].prefix, self.nets[far].kind
        if kind == "ground":
            chain.way = _DOWN
        elif kind == "supply":
            in_line = prefix in _IN_LINE or self.nets[net].kind == "supply"
            chain.way = 0 if in_line else _UP
        elif far in self.levels:
            chain.way = _DOWN if self.levels[far] > 0 else _UP
        elif prefix not in _IN_LINE and self._is_plain(far) or prefix not in (*_IN_LINE, "C"):
            for other, beyond in self._two_pinned(far):
                if other in (key, *seen) or beyond == net:
                    continue
                if self.parts[other].prefix == "C" and not self._is_plain(far):
                    continue
                rest = self._chain(far, other, beyond, (*seen, key))
                if rest.way:
                    return _Chain(chain.parts + rest.parts, rest.way)
        return chain

    def _is_plain(self, net: int) -> bool:
        """True when *net* only joins two pins."""
        return not self.nets[net].name and len(self.nets[net].pins) == 2

    def _next(self, net: int, ways: Sequence[int]) -> Optional[_Chain]:
        """Return the next waiting chain on *net* that goes one of *ways*.

        One that leads back to the main part comes first, so that it is close.
        """
        for key in self.waiting:
            ends = self.ends[key]
            if len(ends) == 1 and ends[0][1] == net and (net, key) not in self.failed and _UP in ways:
                return _Chain([(key, None)], _UP)
        if self.nets[net].kind == "ground":
            return None  # parts hang from their other side
        chains = [
            chain for key, far in self._two_pinned(net)
            if (net, key) not in self.failed and (chain := self._chain(net, key, far)).way in ways
            and not (chain.way == 0 and self._is_drawn(far))
        ]
        return min(chains, key=lambda chain: not any(self._leads_back(far) for _, far in chain.parts), default=None)

    def _leads_back(self, net: Optional[int]) -> bool:
        return net is not None and self.nets[net].kind == "signal" and (net in self.levels or self._on_big_part(net))

    def _is_drawn(self, net: Optional[int]) -> bool:
        """True when a signal has pins on the drawing.  A supply can have several symbols."""
        if net is None or self.nets[net].kind != "signal":
            return False
        return any(other == net for other, _ in self.pins.values())

    def _turn(self, pin: Pin, shape: Shape, outward: Point) -> int:
        for turns in range(4):
            if turned(pin.outward, turns) == outward:
                return turns
        return 0

    def _column(self, net: int, chain: _Chain, x: int, y: int, way: int, drop: int = 0) -> _Column:
        """Return the parts of *chain* below or above the point *x*, *y*."""
        column = _Column()
        at = y + way * drop
        if drop:
            column.wires.append(((x, y), (x, at), net))
        for number, (key, far) in enumerate(chain.parts):
            part, ends = self.parts[key], self.ends[key]
            near_pin = next(pin for pin, other in ends if other == net)
            turns = self._turn(near_pin, part.shape, (0, -way))
            shape = part.shape.turned(turns)
            spots = {pin.number: pin.position for pin in shape.pins}
            near = spots[near_pin.number]
            place = Place(x - near[0], at - near[1], turns)
            body = shape.body.moved(place.x, place.y)
            place.texts = beside(body, len(part.texts))
            column.places.append((key, place, shape))
            column.solids += [body, *(spot.box(text) for spot, text in zip(place.texts, part.texts))]
            if len(ends) == 1:
                column.end = None, (x, at)
                return column
            far_pin = next(pin for pin, _ in ends if pin is not near_pin)
            x, at = place.x + spots[far_pin.number][0], place.y + spots[far_pin.number][1]
            if number < len(chain.parts) - 1 and far is not None:
                node = x, at
                if not self._is_plain(far):  # room for the wire or label that leaves here
                    node = x, at + way * GRID
                    column.wires += [((x, at), node, far), (node, (x, at + way * _STEP), far)]
                    at += way * _STEP
                column.nodes.append((far, node))
                net = far
            else:
                column.end = far, (x, at)
        return column

    def _drop(self, net: int, chain: _Chain, x: int, y: int, way: int) -> int:
        """Return how much lower a chain has to hang to be reached from the main part."""
        column = self._column(net, chain, x, y, way)
        low = 0
        for number, point in [*column.nodes, column.end]:
            if number is None:
                continue
            target = self.levels.get(number)
            if target is None and number != column.end[0] and self._on_big_part(number):
                target = self.limits[1 if way == _DOWN else 0]
            if target is not None and target * way > 0:
                low = max(low, (target - point[1]) * way)
        return -(-low // GRID) * GRID

    def _on_big_part(self, net: int) -> bool:
        return any(self._is_big(key) for key, _ in self.nets[net].pins)

    def _fits(self, column: _Column) -> bool:
        return (
            all(self._free(box, GRID * 3 // 4) for box in column.solids)
            and all(self._clear(*wire) for wire in column.wires)
            and all(self._pins_clear(*placed) for placed in column.places)
        )

    def _commit(self, column: _Column, way: int, *, finish: bool = True, side: int = 1) -> None:
        for key, place, shape in column.places:
            self._put(key, place, shape)
        self.wires += column.wires
        net, end = column.end
        if finish and net is not None and self.nets[net].kind != "signal":
            self._finish_upright(net, end, way)
        nodes = column.nodes + ([(net, end)] if net is not None and self.nets[net].kind == "signal" else [])
        for number, point in nodes:
            if number in self.levels:
                continue
            if self.nets[number].name or self._next(number, (_UP, _DOWN, 0)):
                lane = _Lane(number, *point, side, [_UP, _DOWN])
                if (number, point) == (net, end):  # below the part, clear of its texts
                    low = end[1] + way * _STEP
                    if self._clear(end, (end[0], low), number):
                        self._wire(end, (end[0], low), number)
                        lane = _Lane(number, end[0], low, side)
                self._run(lane)

    # ------------------------------------------------------------- lanes

    def _hang(self, lane: _Lane, chain: _Chain, way: int) -> bool:
        """Hang *chain* on *lane*, at the first place with room for it."""
        lined_up = lane.hung == [-way] and self.parts[chain.parts[0][0]].prefix != "C"
        first = 0 if lane.bare or lined_up else 1 if lane.hung else 2
        drop = self._drop(lane.net, chain, lane.x, lane.y, way)
        for step in range(first, _REACH):
            x = lane.x + lane.way * step * _STEP
            column = self._column(lane.net, chain, x, lane.y, way, drop)
            net, end = column.end
            named = net is not None and self.nets[net].kind != "signal"
            if (
                self._clear((lane.x, lane.y), (x, lane.y), lane.net) and self._fits(column)
                and (not named or self._free(self._name_area(net, end, way)))
            ):
                self._wire((lane.x, lane.y), (x, lane.y), lane.net)
                lane.hung = [*lane.hung, way] if x == lane.x else [way]
                lane.x, lane.bare = x, False
                self._commit(column, way, side=lane.way)
                return True
        self.failed.add((lane.net, chain.parts[0][0]))
        return False

    def _hang_all(self, lane: _Lane, way: int) -> None:
        while chain := self._next(lane.net, (way,)):
            self._hang(lane, chain, way)

    def _in_line(self, lane: _Lane) -> Optional[_Lane]:
        """Put the next part of the signal path on *lane* and return the lane after it."""
        while chain := self._next(lane.net, (0,)):
            key, far = chain.parts[0]
            part, ends = self.parts[key], self.ends[key]
            near_pin, far_pin = (ends[0][0], ends[1][0]) if ends[0][1] == lane.net else (ends[1][0], ends[0][0])
            turns = self._turn(near_pin, part.shape, (-lane.way, 0))
            shape = part.shape.turned(turns)
            spots = {pin.number: pin.position for pin in shape.pins}
            start = lane.x
            if self.names[lane.net] and self.nets[lane.net].symbol is None and not lane.ends_named:
                spin = 3 if lane.way > 0 else 1
                self.crowded += self._covers(self._label_area(lane.net, (lane.x, lane.y), spin), lane.net)
                self._add_label(lane.net, (lane.x, lane.y), spin)
                lane.ends_named = True
                width = -(-text_width(self.names[lane.net]) // _STEP) * _STEP
                start = lane.x + lane.way * width
            for step in range(0 if lane.bare else 1, _REACH):
                x = start + lane.way * step * _STEP
                near, away = spots[near_pin.number], spots[far_pin.number]
                place = Place(x - near[0], lane.y - near[1], turns)
                body = shape.body.moved(place.x, place.y)
                place.texts = above(body, len(part.texts))
                boxes = [body, *(spot.box(text) for spot, text in zip(place.texts, part.texts))]
                reached = self._clear((lane.x, lane.y), (x, lane.y), lane.net)
                if reached and all(map(self._free, boxes)) and self._pins_clear(key, place, shape):
                    self._wire((lane.x, lane.y), (x, lane.y), lane.net)
                    self._put(key, place, shape)
                    lane.x, lane.hung, lane.bare = x, [], False
                    if far is None:
                        return None
                    return _Lane(far, place.x + away[0], place.y + away[1], lane.way)
            self.failed.add((lane.net, key))
        return None

    def _run(self, lane: _Lane) -> None:
        """Draw everything that hangs on *lane*, and on the lanes after it."""
        self._hang_all(lane, _DOWN)
        self._hang_all(lane, _UP)
        self._carry_on(lane)

    def _carry_on(self, lane: _Lane) -> None:
        after = self._in_line(lane)
        self._end(lane, in_line=after is not None)
        if after:
            self._run(after)

    def _end(self, lane: _Lane, in_line: bool = False) -> None:
        """Give the net of *lane* its symbol or label."""
        net = self.nets[lane.net]
        if lane.ends_named or net.symbol is None and not self.names[lane.net]:
            return
        way, spin = self._natural_way(lane.net), 3 if lane.way > 0 else 1
        if (lane.x, lane.y) in self.flags and self.pins[lane.x, lane.y][1] == (0, way):
            self._finish_upright(lane.net, (lane.x, lane.y), way)
            return
        if net.symbol:
            first = 0 if lane.hung or in_line or lane.bare else 1
        else:
            first = 1 if lane.hung and not in_line else 0
        for step in range(first, _REACH):
            end = lane.x + lane.way * step * _STEP, lane.y
            area = self._symbol_area(lane.net, end, way)[0] if net.symbol else self._label_area(lane.net, end, spin)
            free = self._free(area, 0 if net.symbol else GRID // 3) and not self._touches_line(area, lane.net)
            if free and self._clear((lane.x, lane.y), end, lane.net):
                break
        else:
            end = lane.x, lane.y
            area = self._symbol_area(lane.net, end, way)[0] if net.symbol else self._label_area(lane.net, end, spin)
            self.crowded += self._covers(area, lane.net)
        self._wire((lane.x, lane.y), end, lane.net)
        lane.x = end[0]
        if net.symbol:
            self._add_symbol(lane.net, end, way)
        else:
            self._add_label(lane.net, end, spin)

    # --------------------------------------------------- parts with many pins

    def _place_big(self, key: str, origin: Optional[Point] = None) -> None:
        part = self.parts[key]
        turns, mirror = self._facing(part)
        shape = part.shape.turned(turns, mirror)
        if origin is None:
            origin = self._beside_the_rest(key, shape)
        else:
            self.top = min(0, -(-(shape.body.top + _STEP) // _STEP) * _STEP)
        place = Place(*origin, turns, mirror)
        self._put(key, place, shape)
        body = shape.body.moved(*origin)
        sides: Dict[Point, List[Tuple[Point, Optional[int]]]] = {way: [] for way in ((0, -1), (0, 1), (-1, 0), (1, 0))}
        seen = set()
        for pin in shape.pins:
            end = origin[0] + pin.position[0], origin[1] + pin.position[1]
            if end not in seen and pin.outward in sides:
                seen.add(end)
                sides[pin.outward].append((end, self.pins[end][0]))

        self.levels = {}
        self._upright_pins(sorted(sides[0, -1]), _UP)
        self._upright_pins(sorted(sides[0, 1]), _DOWN)
        self._big_texts(key, place, body, sides)
        extent = [box for box in self.solids if box.left < body.right and body.left < box.right]
        self.limits = (
            min(box.top for box in extent) // _STEP * _STEP - GRID,
            -(-max(box.bottom for box in extent) // _STEP) * _STEP + GRID,
        )

        lanes = [lane for way in (-1, 1) for lane in self._lanes(sides[way, 0], way)]
        side_nets = {lane.net for lane in lanes}
        # Beyond the inductor of a switching regulator is the output, which its feedback divider hangs on.
        through = {
            lane.net: far for lane in lanes for key, far in self._two_pinned(lane.net)
            if self.parts[key].prefix == "L" and far is not None
        }
        side_nets.update(through.values())
        # A divider hangs on the wire above it, not on the pin at its middle.
        lanes = [lane for lane in lanes if not self._is_middle(lane.net, side_nets)]
        busy = [lane for lane in lanes if self._next(lane.net, (_UP, _DOWN, 0))]
        for way in (-1, 1):
            named = [
                lane for lane in busy if lane.way == way and self.names[lane.net]
                and self.nets[lane.net].kind == "signal" and self._next(lane.net, (_UP, _DOWN))
            ]
            if len(named) > self.style.most_hung:
                busy = [lane for lane in busy if lane not in named]
        for lane in lanes:
            if lane not in busy and self.nets[lane.net].kind == "signal":
                self._end(lane)
        for lane in [lane for lane in busy if lane.net in through]:
            busy.remove(lane)
            lanes.remove(lane)
            self._carry_on(lane)
        grounds = [lane for lane in lanes if lane not in busy and self.nets[lane.net].kind == "ground"]
        grounds.sort(key=lambda lane: -lane.y)
        if self.style.grounds_first:
            for lane in grounds:
                self._end(lane)
        for lane in sorted(busy, key=lambda lane: -lane.y):
            self._hang_all(lane, _DOWN)
        if not self.style.grounds_first:
            for lane in grounds:
                self._end(lane)
        for lane in sorted(lanes, key=lambda lane: lane.y):
            if lane in busy:
                self._hang_all(lane, _UP)
                if self.style.supplies_first and self.nets[lane.net].kind == "supply":
                    busy.remove(lane)
                    self._carry_on(lane)
            elif self.nets[lane.net].kind == "supply":
                self._end(lane)
        for lane in busy:
            self._carry_on(lane)
        self._bridges(sides)

    def _bridges(self, sides: Dict[Point, List[Tuple[Point, Optional[int]]]]) -> None:
        """Put parts between a pin on the left and one on the right level under or over the part."""
        left, right = ({net: point for point, net in reversed(sides[way, 0])} for way in (-1, 1))
        for key in list(self.waiting):
            ends = sorted(self.ends[key], key=lambda end: end[1] not in left)
            if self._is_big(key) or len(ends) != 2 or ends[0][1] not in left or ends[1][1] not in right:
                continue
            part = self.parts[key]
            turns = self._turn(ends[0][0], part.shape, (-1, 0))
            shape = part.shape.turned(turns)
            middle = (min(x for (x, _), _ in sides[-1, 0]) + max(x for (x, _), _ in sides[1, 0])) // 2
            over = left[ends[0][1]][1] < min(point[1] for point, _ in sides[1, 0])
            for step in range(1, _REACH):
                y = self.limits[0] - step * _STEP if over else self.limits[1] + step * _STEP
                place = Place(middle // _STEP * _STEP, -(-y // _STEP) * _STEP, turns)
                body = shape.body.moved(place.x, place.y)
                place.texts = above(body, len(part.texts))
                texts = [spot.box(text) for spot, text in zip(place.texts, part.texts)]
                if all(self._free(box, GRID // 2) for box in (body, *texts)) and self._pins_clear(key, place, shape):
                    self._put(key, place, shape)
                    break

    def _facing(self, part: BlockPart) -> Tuple[int, str]:
        """Return the turns and mirroring of a part with many pins."""
        if part.turns is not None or part.mirror:
            return part.turns or 0, part.mirror
        ends = self.ends[part.key]
        if part.prefix == "Q" and len(ends) == 3:
            up = next((net for pin, net in ends if pin.outward == (0, -1)), None)
            down = next((net for pin, net in ends if pin.outward == (0, 1)), None)
            kinds = [self.nets[net].kind if net is not None else "signal" for net in (up, down)]
            if kinds[0] == "ground" or kinds[1] == "supply" != kinds[0]:
                return 0, "x"
        # A connector that comes first is where signals enter, so it faces right.
        first = next(iter(self.parts)) == part.key and len(self.parts) > 1
        if part.prefix == "J" and first and all(pin.outward == (-1, 0) for pin, _ in ends):
            return 0, "y"
        return 0, ""

    def _beside_the_rest(self, key: str, shape: Shape) -> Point:
        """Return a place next to what is drawn already, level with a net they share."""
        drawn = self._extent()
        spots = {pin.number: pin for pin in shape.pins}
        anchors: Dict[int, Tuple[Point, Point]] = {}
        for point, (net, outward) in self.pins.items():
            if net is not None:
                anchors.setdefault(net, (point, outward))
        way, y = 1, 0
        for name_matters in (False, True):  # what is joined by a wire counts most
            shared = [
                (spots[pin.number], anchors[net]) for pin, net in self.ends[key]
                if net in anchors and self.nets[net].kind == "signal" and bool(self.nets[net].name) == name_matters
            ]
            if shared:
                pin, (point, outward) = shared[0]
                way = outward[0] or 1
                facing = [(p, a) for p, a in shared if p.outward == (-way, 0) and a[1] == (way, 0)]
                pin, (point, outward) = (facing or shared)[0]
                y = point[1] - pin.position[1]
                break
        area = Box.around([
            (shape.body.left, shape.body.top), (shape.body.right, shape.body.bottom),
            *(pin.position for pin in shape.pins),
        ])
        gap = self.style.gap * _STEP
        x = drawn.right + gap - area.left if way > 0 else drawn.left - gap - area.right
        return (-(-x // _STEP) if way > 0 else x // _STEP) * _STEP, y

    def _is_middle(self, net: int, side_nets: Set[int]) -> bool:
        """True when a divider from another wire of the part to ground has *net* in its middle."""
        others = [far for key, far in self._two_pinned(net) if self.parts[key].prefix != "C" and far is not None]
        grounded = [far for far in others if self.nets[far].kind == "ground"]
        return bool(grounded) and any(far in side_nets for far in others if far not in grounded)

    def _upright_pins(self, pins: List[Tuple[Point, Optional[int]]], way: int) -> None:
        """Draw what is on the pins at the top or bottom of a part."""
        for group, net in _groups(pins):
            for a, b in zip(group, group[1:]):
                if self._clear(a, b, net):
                    self._wire(a, b, net)
            point = group[0]
            if self.nets[net].kind != "signal":
                self._finish_upright(net, point, way)
                continue
            chain = self._next(net, (way,))
            if chain is None:
                if self.names[net] and not self._next(net, (_UP, _DOWN, 0)):
                    self._finish_upright(net, point, way)
                continue
            column = self._column(net, chain, *point, way, _STEP)
            if not self._fits(column):
                continue
            self.levels[net] = point[1]
            self._commit(column, way)
            if self.names[net]:
                self._end(_Lane(net, *point, 1))

    def _big_texts(
        self, key: str, place: Place, body: Box, sides: Dict[Point, List[Tuple[Point, Optional[int]]]],
    ) -> None:
        """Find a place for the reference and value of a part with many pins."""
        texts = self.parts[key].texts
        if not texts:
            return
        count = len(texts)
        choices: List[Tuple[TextPlace, ...]] = []
        if not sides[1, 0]:
            choices.append(beside(body, count))
        elif not sides[-1, 0]:
            choices.append(beside(body, count, "right"))
        if self.parts[key].prefix == "J":
            choices.clear()
        over = sorted({box.right + GRID for box in self.solids if box.bottom <= body.top and box.right > body.left})
        under = sorted({box.right + GRID for box in self.solids if box.top >= body.bottom and box.right > body.left})
        for lift in range(0, 12):
            for x in (body.left, *over):
                if x < body.right + _STEP:
                    choices.append(tuple(
                        TextPlace(x, body.top - GRID - lift * GRID - (count - 1 - n) * _LINE) for n in range(count)
                    ))
            for x in (body.left, *under):
                if x < body.right + _STEP:
                    choices.append(tuple(
                        TextPlace(x, body.bottom + GRID + lift * GRID + n * _LINE) for n in range(count)
                    ))
        fallback = choices[0]
        place.texts = next(
            (spots for spots in choices if all(self._free(spot.box(text), 0) for spot, text in zip(spots, texts))),
            fallback,
        )
        self.solids += [spot.box(text) for spot, text in zip(place.texts, texts)]

    def _lanes(self, pins: List[Tuple[Point, Optional[int]]], way: int) -> List[_Lane]:
        """Return a lane for each connected pin on one side, one for neighbours on the same net."""
        lanes = []
        for group, net in _groups(sorted(pins, key=lambda entry: entry[0][1])):
            start = group[-1] if self.nets[net].kind == "ground" else group[0]
            if len(group) > 1:
                x = start[0] + way * _STEP
                for a in group:
                    self._wire(a, (x, a[1]), net)
                for a, b in zip(group, group[1:]):
                    self._wire((x, a[1]), (x, b[1]), net)
                start = x, start[1]
            lanes.append(_Lane(net, *start, way))
        return lanes

    # ----------------------------------------------- parts without a main part

    def _start(self) -> Point:
        """Return where the next group of parts begins."""
        if not self.solids:
            return 0, 0
        drawn = self._extent()
        return -(-(drawn.right + 3 * _STEP) // _STEP) * _STEP, self.top

    def _bank(self, net: int) -> None:
        """Draw the waiting parts of a supply in a row, such as decoupling capacitors."""
        if not self._next(net, (_DOWN,)) and not self._next(net, (0,)):
            return
        lane = _Lane(net, *self._start(), 1, bare=True)
        start = lane.x, lane.y
        if self.nets[net].symbol:
            self._add_symbol(net, start, _UP)
        elif self.names[net]:
            self._add_label(net, start, 1)
        lane.ends_named = True
        feet: List[Tuple[int, Point]] = []
        while chain := self._next(net, (_DOWN, 0)):
            if chain.way == 0 and (chain.parts[0][1] is None or self.nets[chain.parts[0][1]].kind == "supply"):
                self.failed.add((net, chain.parts[0][0]))  # goes on to another supply
                continue
            for step in range(0 if lane.bare else 1, _REACH):
                x = lane.x + step * _STEP
                column = self._column(net, chain, x, lane.y, _DOWN)
                foot, end = column.end
                grounded = foot is not None and self.nets[foot].kind == "ground"
                below = [self._symbol_area(foot, end, _DOWN)[0]] if grounded and self.nets[foot].symbol else []
                reached = self._clear((lane.x, lane.y), (x, lane.y), net)
                if reached and self._fits(column) and all(map(self._free, below)):
                    self._wire((lane.x, lane.y), (x, lane.y), net)
                    lane.x, lane.bare = x, False
                    self._commit(column, _DOWN, finish=not grounded)
                    if grounded:
                        feet.append((foot, end))
                        self.solids += below  # kept free for its symbol
                    break
            else:
                self.failed.add((net, chain.parts[0][0]))
        self._join_feet(feet)
        while chain := self._next(net, (_UP,)):
            self._hang(lane, chain, _UP)

    def _join_feet(self, feet: List[Tuple[int, Point]]) -> None:
        """Put parts next to each other on one ground wire."""
        reserved = [self._symbol_area(net, end, _DOWN)[0] for net, end in feet if self.nets[net].symbol]
        for area in reserved:
            self.solids.remove(area)
        before: Optional[Tuple[int, Point]] = None
        for net, end in feet:
            if before and before[0] == net and before[1][1] == end[1] and self._clear(before[1], end, net):
                self._wire(before[1], end, net)
            else:
                self._finish_upright(net, end, _DOWN)
            before = net, end

    def _loose(self, net: int) -> None:
        """Draw the waiting parts of *net* on a wire of their own."""
        if self._is_drawn(net) and self.nets[net].kind == "signal" or not self._next(net, (_UP, _DOWN, 0)):
            return
        self._run_from(net, self._start())

    def _run_from(self, net: int, start: Point) -> None:
        """Draw the waiting parts of *net* on a wire that begins with its name."""
        lane = _Lane(net, *start, 1, bare=True)
        if self.nets[net].kind == "signal" and self.names[net]:
            label = self._label_area(net, (0, 0), 1)
            lane.x += -(-(label.right - label.left) // _STEP) * _STEP if self.solids else 0
            self._add_label(net, (lane.x, lane.y), 1)
            lane.bare, lane.ends_named = False, True
        self._run(lane)

    def _rows(self) -> None:
        """Draw what hangs on named signals and found no room, in rows below the rest."""
        self.failed.clear()
        waiting = [
            net for net, entry in enumerate(self.nets)
            if entry.kind == "signal" and self.names[net] and self._next(net, (_UP, _DOWN))
        ]
        if not waiting:
            return
        drawn = self._extent()
        left, width = drawn.left // _STEP * _STEP, max(drawn.right - drawn.left, _ROW)
        x, y = left, drawn.bottom
        for net in waiting:
            if not self._next(net, (_UP, _DOWN)):
                continue  # drawn with the one before
            if x == left:
                below = self._extent().bottom + (8 if any(self._next(n, (_UP,)) for n in waiting) else 3) * _STEP
                y = -(-below // _STEP) * _STEP
            before = len(self.solids)
            self._run_from(net, (x, y))
            x = -(-max(box.right for box in self.solids[before:]) // _STEP) * _STEP + 2 * _STEP
            if x > left + width:
                x = left

    # ---------------------------------------------------------- what is left

    def _points(self, net: Optional[int]) -> List[Point]:
        if net is None:
            return []
        return [point for point, (other, _) in self.pins.items() if other == net] + [
            end for a, b, other in self.wires if other == net for end in (a, b)
        ]

    def _leftovers(self) -> None:
        """Place each waiting part where its wires are shortest."""
        for key in list(self.waiting):
            part = self.parts[key]
            targets = [
                (pin.number, self._points(net)) for pin, net in self.ends[key]
                if net is not None and self.nets[net].kind == "signal"
            ]
            targets = [(number, points) for number, points in targets if points]
            drawn = self._extent()
            best: Optional[Tuple[int, Place, Shape]] = None
            columns = range(drawn.left // _STEP - 4, drawn.right // _STEP + 6)
            rows = range(drawn.top // _STEP - 4, drawn.bottom // _STEP + 6)
            for turns in (0,) if self._is_big(key) else range(4):
                shape = part.shape.turned(turns)
                spots = {pin.number: pin.position for pin in shape.pins}
                level = any(pin.outward[0] for pin in shape.pins)
                for x, y in ((column * _STEP, row * _STEP) for column in columns for row in rows):
                    cost = sum(
                        min(abs(x + spots[number][0] - px) + abs(y + spots[number][1] - py) for px, py in points)
                        for number, points in targets
                    ) if targets else abs(x - drawn.right) + abs(y)
                    if best and cost >= best[0]:
                        continue
                    body = shape.body.moved(x, y)
                    texts = above(body, len(part.texts)) if level else beside(body, len(part.texts))
                    room = [
                        body.joined(Box.around([(x + px, y + py) for px, py in spots.values()])).grown(GRID),
                        *(spot.box(text) for spot, text in zip(texts, part.texts)),
                    ]
                    if all(map(self._free, room)):
                        best = cost, Place(x, y, turns, "", texts), shape
            if best is None:
                raise NoRoom(f"There is no room for {key} in the drawing.")
            self._put(key, best[1], best[2])

    # ------------------------------------------------------------- joining

    def _components(self, net: int) -> List[Tuple[List[Point], List[Wire]]]:
        """Return what of *net* is connected so far, as points and wires."""
        groups: List[Tuple[Set[Point], List[Wire]]] = []
        items: List[Tuple[Set[Point], List[Wire]]] = [
            ({point}, []) for point, (other, _) in self.pins.items() if other == net
        ] + [({wire[0], wire[1]}, [wire]) for wire in self.wires if wire[2] == net]
        for points, wires in items:
            touching = [
                group for group in groups
                if points & group[0]
                or any(_on_wire(point, a, b) for a, b, _ in group[1] for point in points)
                or any(_on_wire(point, a, b) for a, b, _ in wires for point in group[0])
            ]
            for group in touching:
                groups.remove(group)
                points, wires = points | group[0], wires + group[1]
            groups.append((points, wires))
        return [(sorted(points), wires) for points, wires in groups]

    def _join(self, net: int) -> None:
        """Connect the pieces of *net* with wires, or with its name."""
        kind = self.nets[net].kind
        parts = self._components(net)
        limit = _SHORT_WIRE if self.names[net] else _LONG_WIRE
        while kind == "signal" and len(parts) > 1:
            routes = []
            for number, (points, wires) in enumerate(parts):
                if any((net, point) in self.named for point in points):
                    continue  # its label is enough
                rest = [other for index, other in enumerate(parts) if index != number]
                if route := self._route(net, (points, wires), rest, limit):
                    routes.append(route)
            if not routes:
                break
            _, path = min(routes)
            for a, b in zip(path, path[1:]):
                self._wire(a, b, net)
            parts = self._components(net)

        if kind == "signal" and not self.names[net]:
            if len(parts) < 2:
                return
            self.names[net] = self._made_up_name(net)
        for points, wires in parts:
            if not any((net, point) in self.named for point in points):
                self._name(net, points, wires)

    def _made_up_name(self, net: int) -> str:
        key, number = max(self.nets[net].pins, key=lambda pin: len(self.ends[pin[0]]))
        pin = next(p for p in self.parts[key].shape.pins if p.number == number)
        owner = self.parts[key].texts[0] if self.parts[key].texts else key
        name = re.sub(r"\W+", "_", f"{owner}_{pin.name.strip('~') or number}")
        while name in self.names:
            name += "_"
        return name

    def _name(self, net: int, points: Sequence[Point], wires: Sequence[Wire]) -> None:
        """Put the symbol or label of *net* on one connected piece of it."""
        wired = {end for wire in wires for end in wire[:2]}
        loose = [point for point in points if point in self.pins and point not in wired]
        for point in loose or [point for point in points if point in self.pins] or points:
            outward = self.pins[point][1] if point in self.pins else (1, 0)
            if self.nets[net].symbol or point in loose:
                if outward[1]:
                    self._finish_upright(net, point, outward[1])
                else:
                    self._end(_Lane(net, *point, outward[0]))
                return
        for point in points:
            for spin in (3, 1, 2, 4):
                if self._free(self._label_area(net, point, spin), 0):
                    self._add_label(net, point, spin)
                    return
        self.crowded += self._covers(self._label_area(net, points[0], 3), net)
        self._add_label(net, points[0], 3)

    # ------------------------------------------------------------- routing

    def _route(self, net: int, start: _Piece, goals: Sequence[_Piece], limit: int) -> Optional[Tuple[int, List[Point]]]:
        """Return the best wire from one piece of *net* to another, and its cost."""
        def on_grid(piece: _Piece) -> Set[Point]:
            found = {point for point in piece[0] if not (point[0] % GRID or point[1] % GRID)}
            for a, b, _ in piece[1]:
                if a in found and b in found:
                    found.update(_steps(a, b))
            return found

        targets = {point for goal in goals for point in on_grid(goal)}
        sources = on_grid(start)
        if not targets or not sources:
            return None
        area = self._extent().grown(4 * _STEP)
        blocked, crossed, close = self._obstacles(net)
        queue: List[Tuple[int, int, Point, Point, Optional[int]]] = []
        steps: List[Tuple[Point, Optional[int]]] = []  # each with the one before it
        best: Dict[Tuple[Point, Point], int] = {}
        for point in sorted(sources):
            steps.append((point, None))
            heapq.heappush(queue, (0, len(steps) - 1, point, (0, 0), None))
        while queue:
            cost, step, point, heading, _ = heapq.heappop(queue)
            if cost > limit:
                return None
            if point in targets and heading != (0, 0):
                path = []
                number: Optional[int] = step
                while number is not None:
                    path.append(steps[number][0])
                    number = steps[number][1]
                return cost, _corners(path[::-1])
            if best.get((point, heading), limit + 1) <= cost and heading != (0, 0):
                continue
            best[point, heading] = cost
            for way in ((1, 0), (0, 1), (-1, 0), (0, -1)):
                if way == (-heading[0], -heading[1]) and heading != (0, 0):
                    continue
                if point in crossed and heading not in ((0, 0), way):
                    continue  # no corner on top of another wire
                after = point[0] + way[0] * GRID, point[1] + way[1] * GRID
                if after in blocked or after in sources or not area.contains(Box(*after, *after)):
                    continue
                if after in crossed and (crossed[after] == bool(way[0]) or after in targets):
                    continue
                more = 1 + (_CROSSING if after in crossed else 0)
                more += _NEAR_A_PIN if after in close and after not in targets else 0
                if heading == (0, 0):
                    # A wire leaves a pin straight.
                    outward = self.pins.get(point, (None, way))[1]
                    more += _BEND if way != outward else 0
                elif way != heading:
                    more += _BEND
                if after in targets and after in self.pins and way == self.pins[after][1]:
                    continue  # through the part
                steps.append((after, step))
                heapq.heappush(queue, (cost + more, len(steps) - 1, after, way, None))
        return None

    def _obstacles(self, net: int) -> Tuple[Set[Point], Dict[Point, bool], Set[Point]]:
        """Return the grid points no wire of *net* may use, those it can cross, and those next to a pin.

        Of the points it can cross, tell whether the wire there is level.
        """
        blocked: Set[Point] = set()
        for solid in self.solids:
            wide = solid.grown(GRID // 3)
            for x in range(-(-wide.left // GRID), wide.right // GRID + 1):
                blocked.update((x * GRID, y * GRID) for y in range(-(-wide.top // GRID), wide.bottom // GRID + 1))
        close: Set[Point] = set()
        for end, root, _ in self.stems:
            blocked.update(point for point in _steps(end, root) if point != end)
        crossed: Dict[Point, bool] = {}
        for point, (other, outward) in self.pins.items():
            if other != net or other is None:
                blocked.add(point)
                close.add((point[0] + outward[0] * GRID, point[1] + outward[1] * GRID))
            else:
                blocked.discard(point)
        for a, b, other in self.wires:
            if other != net:
                blocked.update((a, b))
                crossed.update((point, a[1] == b[1]) for point in _steps(a, b) if point not in (a, b))
            else:
                blocked.difference_update(_steps(a, b))
        return blocked, crossed, close


# ----------------------------------------------------------------- helpers


def _groups(pins: Iterable[Tuple[Point, Optional[int]]]) -> List[Tuple[List[Point], int]]:
    """Return the connected pins, with neighbours on the same net together."""
    groups: List[Tuple[List[Point], Optional[int]]] = []
    for point, net in pins:
        if groups and groups[-1][1] == net:
            groups[-1][0].append(point)
        else:
            groups.append(([point], net))
    return [(points, net) for points, net in groups if net is not None]


def _steps(a: Point, b: Point) -> List[Point]:
    """Return the grid points on a level or upright wire."""
    dx, dy = (b[0] > a[0]) - (b[0] < a[0]), (b[1] > a[1]) - (b[1] < a[1])
    count = max(abs(b[0] - a[0]), abs(b[1] - a[1])) // GRID
    return [(a[0] + n * dx * GRID, a[1] + n * dy * GRID) for n in range(count + 1)]


def _corners(path: Sequence[Point]) -> List[Point]:
    """Drop the points of *path* where it goes straight on."""
    kept: List[Point] = []
    for point in path:
        if len(kept) > 1 and (kept[-2][0] == kept[-1][0] == point[0] or kept[-2][1] == kept[-1][1] == point[1]):
            kept.pop()
        kept.append(point)
    return kept
