"""What is near a place on a board, and where there is room for a part.

A list of positions does not say this: a part reaches from the point where it is
counted from to all sides, connectors far to one of them.  Here every part counts
with its courtyard, the room KiCad keeps free around it.  All lengths are mm, y
points down.
"""

from __future__ import annotations

import math
import os
import re
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

from ..kicad_parser.library import LibraryDiscovery
from ..kicad_parser.pcb import PCBBoard, PCBFootprint, PCBPad, Path2D, read_footprint
from ..kicad_parser.sexpr import parse
from .circuit import reference_key
from .session import KiCadError
from .values import is_ground

__all__ = ["free_space", "nearby"]

Point = Tuple[float, float]
_Line = Tuple[Point, Point]

_SIDES = {"F": "front", "B": "back"}
_SHOWN = 40
_ON_THE_NET = 8
#: This much stays free between a part and the edge of the board.
_EDGE_MM = 0.5
#: Between a part and the pads that come through from the other side.
_PAD_MM = 0.25
_PLACES = 3
#: How far to look and in what steps, until there is room.
_WINDOWS = ((8.0, 0.1), (30.0, 0.25), (250.0, 0.5))


# --------------------------------------------------------------- geometry


def _lines(paths: Iterable[Path2D]) -> List[_Line]:
    return [line for path in paths for line in zip(path, path[1:])]


def _around(paths: Iterable[Path2D]) -> Tuple[float, float, float, float]:
    xs, ys = zip(*(point for path in paths for point in path))
    return min(xs), min(ys), max(xs), max(ys)


def _inside(point: Point, lines: Sequence[_Line]) -> bool:
    x, y = point
    return sum(
        (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1) for (x1, y1), (x2, y2) in lines
    ) % 2 == 1


def _to_line(point: Point, line: _Line) -> float:
    (px, py), ((ax, ay), (bx, by)) = point, line
    dx, dy = bx - ax, by - ay
    along = dx * dx + dy * dy
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / along)) if along else 0.0
    return math.hypot(px - ax - t * dx, py - ay - t * dy)


def _cross(one: _Line, two: _Line) -> bool:
    def turn(a: Point, b: Point, c: Point) -> float:
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    return turn(*one, two[0]) * turn(*one, two[1]) < 0 and turn(*two, one[0]) * turn(*two, one[1]) < 0


def _gap(one: Sequence[_Line], two: Sequence[_Line]) -> float:
    """Return the distance between two areas, 0 when they overlap."""
    if _inside(one[0][0], two) or _inside(two[0][0], one):
        return 0.0
    least = math.inf
    for a in one:
        for b in two:
            if _cross(a, b):
                return 0.0
            least = min(least, _to_line(a[0], b), _to_line(a[1], b), _to_line(b[0], a), _to_line(b[1], a))
    return least


def _direction(x: float, y: float) -> str:
    """Return where a point is, seen from 0, 0, as people say it."""
    across, down = "right" if x > 0 else "left", "below" if y > 0 else "above"
    if max(abs(x), abs(y)) < 0.05:
        return "same place"
    if abs(x) > 2.4 * abs(y):
        return across
    return down if abs(y) > 2.4 * abs(x) else f"{down} {across}"


# ----------------------------------------------------------------- places


class _Place(NamedTuple):
    """What the user or the model named: a part, a pad or a point."""

    name: str
    middle: Point
    lines: List[_Line]
    part: Optional[PCBFootprint] = None
    pads: Tuple[PCBPad, ...] = ()
    net: str = ""  #: of the pad, when it is one


def _place(board: PCBBoard, text: str) -> _Place:
    text = text.strip()
    if match := re.fullmatch(r"\(?\s*(-?\d+(?:\.\d+)?)\s*(?:mm)?\s*[,; ]\s*(-?\d+(?:\.\d+)?)\s*(?:mm)?\s*\)?", text):
        point = float(match[1]), float(match[2])
        return _Place(f"{point[0]:g}, {point[1]:g}", point, [(point, point)])
    # A reference has no point in it, so what follows one is the number of a pad.  KiCad's netlists write U3:7.
    name, _, number = text.replace(":", ".").partition(".")
    part = board.get_footprint(name)
    if part is None:
        prefix = name.rstrip("0123456789")
        close = sorted((f.reference for f in board.footprints if f.reference.startswith(prefix)), key=reference_key)
        hint = f" It has {', '.join(close[:20])}." if name and close else ""
        raise KiCadError(f"There is no part {name!r} on the board.{hint} Name a part (U3), a pad (U3.7) or a place (x,y).")
    if not number:
        middle = part.middle()
        return _Place(part.reference, (middle.x, middle.y), _lines(part.courtyard.get(part.side, ())), part, tuple(part.pads))
    pads = [pad for pad in part.pads if pad.number == number]
    if not pads:
        numbers = ", ".join(dict.fromkeys(pad.number for pad in part.pads if pad.number))
        raise KiCadError(f"{name} has no pad {number!r}. Its pads are {numbers[:400]}.")
    # Several pads can have one number.  The largest is the one that people mean.
    pad = max(pads, key=lambda pad: pad.width * pad.height)
    corners = [(point.x, point.y) for point in pad.corners()[:4]]
    return _Place(f"{name}.{number}", (pad.position.x, pad.position.y), _lines([[*corners, corners[0]]]), part, tuple(pads), pad.net)


def _mm(value: float) -> float:
    return round(value, 2)


def _at(point: Point) -> Dict[str, float]:
    return {"x": round(point[0], 3), "y": round(point[1], 3)}


# ----------------------------------------------------------------- nearby


def nearby(board: PCBBoard, place: str, radius: float = 5.0) -> Dict[str, Any]:
    """Return the parts within *radius* of a part, a pad (``U3.7``) or a point (``x,y``), the closest first.

    ``gap_mm`` is between the courtyards, or from the pad or point to the courtyard; ``centre_mm`` is between the
    middles.  For a pad ``same_net`` has the closest pads on its net, however far they are.
    """
    if radius <= 0:
        raise KiCadError("radius has to be above 0.")
    here = _place(board, place)
    found = []
    for part in board.footprints:
        if part is here.part or not (lines := _lines(path for paths in part.courtyard.values() for path in paths)):
            continue
        left, top, right, bottom = _around(path for paths in part.courtyard.values() for path in paths)
        x, y = here.middle
        reach = max((math.dist(here.middle, point) for line in here.lines for point in line), default=0.0)
        if max(left - x, x - right, top - y, y - bottom) > radius + reach:
            continue
        # A part is where its courtyard is, also when a person says that something is 2 mm away from it.
        gap = _gap(here.lines, lines) if here.lines else math.dist(here.middle, (part.middle().x, part.middle().y))
        if gap <= radius:
            found.append((gap, part))
    found.sort(key=lambda entry: (entry[0], reference_key(entry[1].reference)))
    answer: Dict[str, Any] = {"place": here.name, "position": _at(here.middle)}
    if here.part:
        answer["side"] = _SIDES[here.part.side]
    if board.outline:
        points = [point for line in here.lines for point in line] or [here.middle]
        answer["to_board_edge_mm"] = _mm(min(_to_line(point, line) for line in _lines(board.outline) for point in points))
    if here.net:
        answer.update(net=here.net, same_net=_same_net(board, here))
    answer["parts"] = [_neighbour(here, part, gap) for gap, part in found[:_SHOWN]]
    if len(found) > _SHOWN:
        answer["not_shown"] = f"{len(found) - _SHOWN} more parts. Use a smaller radius."
    return answer


def _neighbour(here: _Place, part: PCBFootprint, gap: float) -> Dict[str, Any]:
    middle = part.middle()
    entry: Dict[str, Any] = {
        "reference": part.reference, "value": part.value, "side": _SIDES[part.side],
        "position": _at((part.position.x, part.position.y)), "gap_mm": _mm(gap),
        "centre_mm": _mm(math.dist(here.middle, (middle.x, middle.y))),
        "direction": _direction(middle.x - here.middle[0], middle.y - here.middle[1]),
    }
    if connected := _connected(here, part):
        entry["connected"] = connected
    return entry


def _connected(here: _Place, part: PCBFootprint) -> List[Dict[str, Any]]:
    """Return the closest pads on each net that both have; ground only when there is nothing else."""
    nets = {pad.net for pad in here.pads} & {pad.net for pad in part.pads} - {""}
    named = [net for net in nets if not is_ground(net)] or list(nets)
    pairs = [_closest(here, part, net) for net in named]
    return [
        {"net": net, "from": f"{here.part.reference}.{a.number}", "to": f"{part.reference}.{b.number}", "mm": _mm(far)}
        for far, net, a, b in sorted(pairs, key=lambda pair: pair[:2])[:4]
    ]


def _closest(here: _Place, part: PCBFootprint, net: str) -> Tuple[float, str, PCBPad, PCBPad]:
    pairs = ((_apart(a, b), net, a, b) for a in here.pads if a.net == net for b in part.pads if b.net == net)
    return min(pairs, key=lambda pair: pair[0])


def _apart(a: PCBPad, b: PCBPad) -> float:
    return math.dist((a.position.x, a.position.y), (b.position.x, b.position.y))


def _same_net(board: PCBBoard, here: _Place) -> List[Dict[str, Any]]:
    parts = [part for part in board.footprints if part is not here.part and any(pad.net == here.net for pad in part.pads)]
    closest = sorted(((*_closest(here, part, here.net), part) for part in parts), key=lambda entry: entry[0])
    return [
        {"pad": f"{part.reference}.{pad.number}", "value": part.value, "side": _SIDES[part.side], "mm": _mm(far)}
        for far, _, _, pad, part in closest[:_ON_THE_NET]
    ]


# ------------------------------------------------------------- free space


class _Raster:
    """The places for the middle of a box, of which those where it hits something are blocked."""

    def __init__(self, around: Point, reach: float, step: float, half: Point) -> None:
        self.step, self.half = step, half
        # On whole steps of the board, so that parts end up in line.
        self.left, self.top = (math.floor((c - reach) / step) * step for c in around)
        self.count = 2 * math.ceil(reach / step) + 1
        self.rows = [bytearray(self.count) for _ in range(self.count)]

    def _span(self, start: float, end: float, first: float) -> range:
        low = max(0, math.ceil((start - first) / self.step - 1e-6))
        return range(low, min(self.count, math.floor((end - first) / self.step + 1e-6) + 1))

    def _block(self, row: bytearray, start: float, end: float, value: int = 1) -> None:
        if span := self._span(start, end, self.left):
            row[span.start:span.stop] = bytes([value]) * len(span)

    def lines(self, lines: Iterable[_Line], gap: float = 0.0) -> None:
        """Block the places where the box comes closer than *gap* to a line."""
        a, b = self.half[0] + gap - 1e-4, self.half[1] + gap - 1e-4
        for (x1, y1), (x2, y2) in lines:
            for number in self._span(min(y1, y2) - b, max(y1, y2) + b, self.top):
                low, high = 0.0, 1.0
                if y1 != y2:
                    y = self.top + number * self.step
                    ends = sorted(((y - b - y1) / (y2 - y1), (y + b - y1) / (y2 - y1)))
                    low, high = max(low, ends[0]), min(high, ends[1])
                    if low > high:
                        continue
                ends = x1 + low * (x2 - x1), x1 + high * (x2 - x1)
                self._block(self.rows[number], min(ends) - a, max(ends) + a)

    def area(self, lines: Sequence[_Line], gap: float = 0.0) -> None:
        """Block the places where the box touches the area inside *lines*."""
        self._fill(lines, 1)
        self.lines(lines, gap)

    def only(self, lines: Sequence[_Line], gap: float) -> None:
        """Block the places that are not wholly inside *lines*.  Use it first."""
        self.rows = [bytearray(b"\1" * self.count) for _ in range(self.count)]
        self._fill(lines, 0)
        self.lines(lines, gap)

    def _fill(self, lines: Sequence[_Line], value: int) -> None:
        for number, row in enumerate(self.rows):
            y = self.top + number * self.step
            crossed = sorted(
                x1 + (y - y1) * (x2 - x1) / (y2 - y1) for (x1, y1), (x2, y2) in lines if (y1 > y) != (y2 > y)
            )
            for start, end in zip(crossed[::2], crossed[1::2]):
                self._block(row, start, end, value)

    def free(self) -> Iterable[Point]:
        for number, row in enumerate(self.rows):
            column = row.find(0)
            while column >= 0:
                yield round(self.left + column * self.step, 4), round(self.top + number * self.step, 4)
                column = row.find(0, column + 1)


class _Body(NamedTuple):
    """A part as it lies at 0, 0 in one direction: its box, and its pads with their nets."""

    rotation: Optional[float]
    box: Tuple[float, float, float, float]
    pads: Dict[str, List[Point]]
    both_sides: bool = False

    @property
    def middle(self) -> Point:
        return (self.box[0] + self.box[2]) / 2, (self.box[1] + self.box[3]) / 2

    @property
    def half(self) -> Point:
        return (self.box[2] - self.box[0]) / 2, (self.box[3] - self.box[1]) / 2


def _bodies(part: PCBFootprint, side: str, rotation: Optional[float] = None) -> List[_Body]:
    """Return *part* on *side*, turned to its four directions or by *rotation*."""
    flip = -1 if side != part.side else 1  # KiCad mirrors a part from top to bottom before it turns it
    own = [part.unturned(*point) for path in part.courtyard.get(part.side, ()) for point in path]
    if not own:
        raise KiCadError(f"{part.reference or part.name} has no size: it has no courtyard and no pads.")
    pads = [(pad.net, part.unturned(pad.position.x, pad.position.y)) for pad in part.pads]
    bodies = []
    for angle in (0.0, 90.0, 180.0, 270.0) if rotation is None else (float(rotation),):
        cos, sin = math.cos(math.radians(angle)), math.sin(math.radians(angle))

        def turned(point: Point, cos: float = cos, sin: float = sin) -> Point:
            x, y = point[0], point[1] * flip
            return x * cos + y * sin, y * cos - x * sin

        nets: Dict[str, List[Point]] = {}
        for net, point in pads:
            nets.setdefault(net, []).append(turned(point))
        bodies.append(_Body(
            angle, _around([[turned(point) for point in own]]), nets,
            any("thru_hole" in pad.type for pad in part.pads),
        ))
    return bodies


def _library_part(name: str, project: str | os.PathLike | None) -> PCBFootprint:
    library, _, footprint = name.partition(":")
    folder = LibraryDiscovery(project).resolve_footprint_library(library)
    file = folder / f"{footprint}.kicad_mod" if folder else None
    if file is None or not file.is_file():
        raise KiCadError(f"The footprint {name!r} was not found. Use library_search to find the right one.")
    return read_footprint(parse(file.read_text(encoding="utf-8")))


def free_space(
    board: PCBBoard, near: str, part: str = "", width: float = 0.0, height: float = 0.0, side: str = "",
    project: str | os.PathLike | None = None, rotation: Optional[float] = None,
) -> Dict[str, Any]:
    """Return the closest places to *near* where a part, or a box of *width* by *height*, fits.

    *part* is one of the board, which may move there, or a footprint of a library.  Its places are what
    ``move_footprint`` and ``add_footprint`` take, turned so that the pad on the net of *near* is closest, or as
    *rotation* says.  Without *side* it is the side of what it is near to.
    """
    here = _place(board, near)
    moved = board.get_footprint(part) if part else None
    if part and moved is None and ":" not in part:
        raise KiCadError(f"There is no part {part!r} on the board. For a part of a library write LIBRARY:FOOTPRINT.")
    if side not in ("", "front", "back"):
        raise KiCadError("side must be front or back.")
    if moved is not None and moved is here.part:
        raise KiCadError(f"{part} cannot be placed near itself. Set near to what it has to be close to.")
    beside = here.part or moved
    on = {"front": "F", "back": "B"}.get(side) or (beside.side if beside else "F")
    if part:
        bodies = _bodies(moved or _library_part(part, project), on, rotation)
    else:
        if width <= 0 or height <= 0:
            raise KiCadError("Give part, or width and height in mm.")
        bodies = [_Body(None, (-w / 2, -h / 2, w / 2, h / 2), {}) for w, h in dict.fromkeys(((width, height), (height, width)))]

    net = here.net if here.net in bodies[0].pads else ""
    if not net and part and rotation is None:
        bodies = bodies[:2]  # turned half way round it needs the same room
    found = _search(board, here, bodies, on, net, moved)
    if not found:
        size = bodies[0].half
        raise KiCadError(
            f"There is no room for {part or 'a box'} of {2 * size[0]:.4g} x {2 * size[1]:.4g} mm on the {_SIDES[on]} of the board."
        )
    answer: Dict[str, Any] = {
        "near": here.name, "side": _SIDES[on], "size": {"width": _mm(2 * bodies[0].half[0]), "height": _mm(2 * bodies[0].half[1])},
        "places": found,
        "note": (
            "x, y and rotation are for move_footprint and add_footprint. " if part else "x and y are the middle of the box. "
        ) + f"The distance is from {here.name} to {'the pad on ' + net if net else 'the middle of the part'}. "
        f"Parts are kept {_EDGE_MM:g} mm from the edge of the board.",
    }
    if bodies[0].both_sides:
        answer["note"] += " Its pads go through the board, so both sides are free there."
    if not board.outline:
        answer["note"] += " The board has no outline yet, so these places can be outside of it."
    return answer


def _search(
    board: PCBBoard, here: _Place, bodies: Sequence[_Body], side: str, net: str, moved: Optional[PCBFootprint],
) -> List[Dict[str, Any]]:
    sides = "FB" if bodies[0].both_sides else side
    copper = [
        *((((track.start.x, track.start.y), (track.end.x, track.end.y)), track.width / 2, "tracks", track.net)
          for track in board.tracks if track.layer[:1] in sides),
        *((((via.position.x, via.position.y),) * 2, via.size / 2, "vias", via.net) for via in board.vias),
    ]
    for reach, step in _WINDOWS:
        # First what no part covers, then of that what has no tracks or vias either.
        places: List[Tuple[float, Point, _Body]] = []
        clear: List[Tuple[float, Point, _Body]] = []
        for body in bodies:
            raster = _Raster(here.middle, reach, step, body.half)
            _block_parts(raster, board, sides, moved)
            places += _ranked(raster, body, here, net)
            if copper:
                for line, half, _, _ in copper:
                    raster.lines([line], half)
                clear += _ranked(raster, body, here, net)
        if places:
            best = _apart_from_each_other(clear if copper else places)
            chosen = sorted([*_apart_from_each_other(places, best), *best], key=lambda place: place[0])
            described = [_described(place, copper) for place in chosen]
            # A place on top of tracks is only of use when it is closer than the first one without.
            first = next((n for n, place in enumerate(described) if "on_top_of" not in place), len(described))
            return described[:first] + [place for place in described[first:] if "on_top_of" not in place][:_PLACES]
    return []


def _block_parts(raster: _Raster, board: PCBBoard, sides: str, moved: Optional[PCBFootprint]) -> None:
    if board.outline:
        raster.only(_lines(board.outline), _EDGE_MM)
    for part in board.footprints:
        if part is moved:
            continue
        for side in sides:
            if side in part.courtyard:
                raster.area(_lines(part.courtyard[side]))
        for pad in part.pads:
            if "thru_hole" in pad.type:
                corners = [(point.x, point.y) for point in pad.corners()[:4]]
                raster.area(_lines([[*corners, corners[0]]]), _PAD_MM)
    for zone in board.zones:
        if zone.forbids & {"footprints", "pads"} and any(zone.on(f"{side}.Cu") for side in sides):
            raster.area(_lines(zone.outline))


def _ranked(raster: _Raster, body: _Body, here: _Place, net: str) -> List[Tuple[float, Point, _Body]]:
    """Return the free places with their distance, where the point of *body* that counts is close."""
    (mx, my), (hx, hy) = body.middle, here.middle
    targets = [(x - mx, y - my) for x, y in body.pads[net]] if net else [(0.0, 0.0)]
    found = [
        (min(math.hypot(x + dx - hx, y + dy - hy) for dx, dy in targets), (x, y), body) for x, y in raster.free()
    ]
    return sorted(found, key=lambda place: place[0])[:4000]


def _apart_from_each_other(
    places: List[Tuple[float, Point, _Body]], others: Sequence[Tuple[float, Point, _Body]] = (),
) -> List[Tuple[float, Point, _Body]]:
    """Return a few of *places*, the closest first, of which each is really another one, also than *others*."""
    chosen: List[Tuple[float, Point, _Body]] = []
    for place in sorted(places, key=lambda place: place[0]):
        apart = 1.5 * min(place[2].half) + 0.5
        if all(math.dist(place[1], other[1]) >= apart for other in (*chosen, *others)):
            chosen.append(place)
            if len(chosen) == _PLACES:
                break
    return chosen


def _described(place: Tuple[float, Point, _Body], copper: Sequence[Any]) -> Dict[str, Any]:
    far, (x, y), body = place
    (w, h), (mx, my) = body.half, body.middle
    entry: Dict[str, Any] = {**_at((x - mx, y - my)), "mm": _mm(far)}
    if body.rotation is not None:
        entry["rotation"] = body.rotation
    else:
        entry["size"] = {"width": _mm(2 * w), "height": _mm(2 * h)}
    box = _lines([[(x - w, y - h), (x + w, y - h), (x + w, y + h), (x - w, y + h), (x - w, y - h)]])
    under: Dict[str, List[str]] = {}
    for line, half, kind, net in copper:
        if min(line[0][0], line[1][0]) - half < x + w and max(line[0][0], line[1][0]) + half > x - w:
            if min(line[0][1], line[1][1]) - half < y + h and max(line[0][1], line[1][1]) + half > y - h:
                if net not in under.get(kind, ()) and _gap(box, [line]) < half:
                    under.setdefault(kind, []).append(net)
    if under:
        entry["on_top_of"] = under
    return entry
