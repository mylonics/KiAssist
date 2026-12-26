"""What is near a place on a board, where there is room for a part, and how long the tracks of a net are.

A list of positions does not say this: a part reaches from the point where it is
counted from to all sides, connectors far to one of them.  Here every part counts
with its courtyard, the room KiCad keeps free around it.  All lengths are mm, y
points down.
"""

from __future__ import annotations

import difflib
import math
import os
import re
from collections import Counter
from fnmatch import fnmatchcase
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

from ..kicad_parser.library import LibraryDiscovery
from ..kicad_parser.pcb import PCBBoard, PCBFootprint, PCBPad, PCBTrack, Path2D, read_footprint
from ..kicad_parser.sexpr import parse
from .circuit import reference_key
from .session import KiCadError
from .values import is_ground

__all__ = ["free_space", "nearby", "tracks_of"]

Point = Tuple[float, float]
_Line = Tuple[Point, Point]

_SIDES = {"F": "front", "B": "back"}
_SHOWN = 40
_SHOWN_TRACKS = 80
_ON_THE_NET = 8
#: This much stays free between a part and the edge of the board.
_EDGE_MM = 0.5
#: Between a part and the pads that come through from the other side.
_PAD_MM = 0.25
_PLACES = 3
#: How far to look and in what steps, until there is room.
_WINDOWS = ((8.0, 0.1), (30.0, 0.25), (250.0, 0.5))
#: Shares of its size that are tried for a part that fits nowhere.
_SMALLER = (0.8, 0.65, 0.5, 0.35, 0.2)


# --------------------------------------------------------------- geometry


def _lines(paths: Iterable[Path2D]) -> List[_Line]:
    return [line for path in paths for line in zip(path, path[1:])]


def _around(paths: Iterable[Path2D]) -> Tuple[float, float, float, float]:
    xs, ys = zip(*(point for path in paths for point in path))
    return min(xs), min(ys), max(xs), max(ys)


def _inside(point: Point, lines: Sequence[_Line]) -> bool:
    x, y = point
    # A single line, such as a track, has no inside.
    return len(lines) > 1 and sum(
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


def _partner(net: str) -> str:
    """Return the other net of a differential pair, for the one that carries the signal as it is."""
    for end, other in (("+", "-"), ("DP", "DM"), ("P", "N")):
        if net.endswith(end):
            return net[:-len(end)] + other
    return ""


def _beside(one: PCBTrack, two: PCBTrack) -> Optional[Tuple[float, float]]:
    """Return the gap between two straight tracks and how long they run side by side, ``None`` when they do not."""
    (ax, ay), (bx, by) = (one.start.x, one.start.y), (one.end.x, one.end.y)
    chord, other = math.dist((ax, ay), (bx, by)), math.dist((two.start.x, two.start.y), (two.end.x, two.end.y))
    if one.layer != two.layer or not chord or not other or one.length > chord * 1.001 or two.length > other * 1.001:
        return None
    dx, dy = (bx - ax) / chord, (by - ay) / chord
    along, across = zip(*(
        ((point.x - ax) * dx + (point.y - ay) * dy, (point.y - ay) * dx - (point.x - ax) * dy) for point in (two.start, two.end)
    ))
    length = min(chord, max(along)) - max(0.0, min(along))
    gap = abs(sum(across)) / 2 - (one.width + two.width) / 2
    return (gap, length) if abs(across[0] - across[1]) < 0.01 * other and length > 0.01 and gap > 0 else None


def _pairs_of(tracks: Dict[str, List[PCBTrack]], nets: Iterable[str]) -> List[Dict[str, Any]]:
    """Return how far apart the two tracks of each differential pair really are.  The net class only says how far they should be."""
    found = []
    for plus in nets:
        gaps: Dict[str, Counter] = {}
        for one in tracks.get(plus, ()):
            if near := [beside for two in tracks.get(_partner(plus), ()) if (beside := _beside(one, two))]:
                least = min(near)[0]
                for gap, length in near:
                    if gap <= 2 * least:  # what is farther is another part of the way
                        gaps.setdefault(one.layer, Counter())[round(gap, 3)] += length
        for layer, lengths in gaps.items():
            (gap, length), *others = lengths.most_common()
            found.append({"nets": [plus, _partner(plus)], "layer": layer, "gap_mm": gap, "side_by_side_mm": _mm(length)})
            if others:
                found[-1]["elsewhere_gap_mm"] = sorted(other for other, _ in others)[:_ON_THE_NET]
    return found


def _nets_like(board: PCBBoard, net: str) -> List[str]:
    """Return the nets with the name or pattern *net*, all of them without one."""
    names = [name for name in board.nets if not net or name == net or fnmatchcase(name, net)]
    if net and not names:
        close = difflib.get_close_matches(net, board.nets, n=5, cutoff=0.4)
        raise KiCadError(f"There is no net {net!r} on the board." + (f" Close: {', '.join(close)}." if close else ""))
    return names


def vias_of(board: PCBBoard, net: str = "") -> Dict[str, Any]:
    """Return how many vias of which size there are, on which nets, and each of them when that is not a long list.

    Args:
        net: A name, or a pattern such as ``/USB_*``.  Empty for all.
    """
    names = set(_nets_like(board, net)) if net else None
    vias = [via for via in board.vias if names is None or via.net in names]
    sizes = Counter((via.size, via.drill, f"{via.layer_from} - {via.layer_to}") for via in vias)
    nets = Counter(via.net or "no net" for via in vias).most_common()
    answer: Dict[str, Any] = {
        "count": len(vias),
        "sizes": [{"size": size, "drill": drill, "layers": layers, "count": number} for (size, drill, layers), number in sizes.most_common()],
        "nets": dict(nets[:_SHOWN]),
    }
    if len(nets) > _SHOWN:
        answer["not_shown"] = f"{len(nets) - _SHOWN} more nets. Give a name or a pattern such as /USB_*."
    if names is not None or len(vias) <= _SHOWN:
        answer["vias"] = [
            {**_at((via.position.x, via.position.y)), "net": via.net, "size": via.size, "drill": via.drill, "id": via.uuid}
            for via in vias[:_SHOWN_TRACKS]
        ]
        if len(vias) > _SHOWN_TRACKS:
            answer["not_shown"] = f"{len(vias) - _SHOWN_TRACKS} more vias."
    return answer


def tracks_of(board: PCBBoard, net: str = "") -> Dict[str, Any]:
    """Return how long and wide the tracks of each net are, the longest first, and the pieces when it is only one.

    With two nets of a differential pair among them, the gap between the two as well.

    Args:
        net: A name, or a pattern such as ``/USB_*``.  Empty for all.
    """
    names = _nets_like(board, net)
    tracks: Dict[str, List[PCBTrack]] = {name: [] for name in names}
    vias = Counter(via.net for via in board.vias)
    for track in board.tracks:
        if track.net in tracks:
            tracks[track.net].append(track)

    def summary(name: str) -> Dict[str, Any]:
        layers: Dict[str, List[PCBTrack]] = {}
        for track in tracks[name]:
            layers.setdefault(track.layer, []).append(track)
        return {
            "net": name, "length_mm": _mm(sum(track.length for track in tracks[name])), "vias": vias[name],
            "layers": {
                layer: {
                    "tracks": len(some), "length_mm": _mm(sum(track.length for track in some)),
                    "widths": sorted({track.width for track in some}),
                }
                for layer, some in layers.items()
            },
        }

    rows = sorted((summary(name) for name in names if tracks[name] or vias[name]), key=lambda row: -row["length_mm"])
    answer: Dict[str, Any] = {"nets": rows[:_SHOWN]}
    if len(rows) > _SHOWN:
        answer["not_shown"] = f"{len(rows) - _SHOWN} more nets. Give a name or a pattern such as /USB_*."
    if pairs := _pairs_of(tracks, [row["net"] for row in rows[:_SHOWN]]):
        answer["pairs"] = pairs
    if len(names) == 1:
        [pieces] = tracks.values()
        answer["tracks"] = [
            {
                "start": _at((track.start.x, track.start.y)), "end": _at((track.end.x, track.end.y)), "layer": track.layer,
                "width": track.width, "id": track.uuid,
            }
            for track in pieces[:_SHOWN_TRACKS]
        ]
        if len(pieces) > _SHOWN_TRACKS:
            answer["not_shown"] = f"{len(pieces) - _SHOWN_TRACKS} more tracks."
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
            rows = self._span(min(y1, y2) - b, max(y1, y2) + b, self.top)
            if x1 == x2 or y1 == y2:
                # Most lines are straight across or down, and block the same in each row.
                if rows and (span := self._span(min(x1, x2) - a, max(x1, x2) + a, self.left)):
                    blocked = b"\1" * len(span)
                    for number in rows:
                        self.rows[number][span.start:span.stop] = blocked
                continue
            for number in rows:
                y = self.top + number * self.step
                ends = sorted(((y - b - y1) / (y2 - y1), (y + b - y1) / (y2 - y1)))
                low, high = max(0.0, ends[0]), min(1.0, ends[1])
                if low <= high:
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
        ends = [y for line in lines for _, y in line]
        for number in self._span(min(ends), max(ends), self.top):
            row, y = self.rows[number], self.top + number * self.step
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


class _Obstacle(NamedTuple):
    """Lines that a part has to keep *gap* away from."""

    lines: List[_Line]
    gap: float
    box: Tuple[float, float, float, float]
    kind: str = ""  #: ``tracks`` or ``vias``
    net: str = ""

    def near(self, point: Point, across: float, down: float) -> bool:
        """Say if it reaches into the box around *point* that goes *across* to both sides, and *down* and up."""
        left, top, right, bottom = self.box
        x, y = max(left - point[0], point[0] - right), max(top - point[1], point[1] - bottom)
        return x < across + self.gap and y < down + self.gap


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
        # Many boards have footprints of a library that is not on this computer.
        same = moved or next((one for one in board.footprints if one.name == part), None)
        bodies = _bodies(same or _library_part(part, project), on, rotation)
    else:
        if width <= 0 or height <= 0:
            raise KiCadError("Give part, or width and height in mm.")
        bodies = [_Body(None, (-w / 2, -h / 2, w / 2, h / 2), {}) for w, h in dict.fromkeys(((width, height), (height, width)))]

    net = here.net if here.net in bodies[0].pads else ""
    if not net and part and rotation is None:
        bodies = bodies[:2]  # turned half way round it needs the same room
    found = _search(board, here, bodies, on, net, moved)
    if not found:
        raise KiCadError(
            f"There is no room for {part or 'a box'} of {_size(bodies[0])} on the {_SIDES[on]} of the board."
            + _what_fits(board, here, bodies, on, moved)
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


def _size(body: _Body) -> str:
    return f"{2 * body.half[0]:.3g} x {2 * body.half[1]:.3g} mm"


def _what_fits(board: PCBBoard, here: _Place, bodies: Sequence[_Body], side: str, moved: Optional[PCBFootprint]) -> str:
    """Say where a part that does not fit has room after all: on the other side, or how large the largest place is."""
    said = ""
    if not bodies[0].both_sides:
        said, other = " Nor on the other side.", {"F": "B", "B": "F"}[side]
        if found := _search(board, here, bodies, other, "", moved):
            return f" On the {_SIDES[other]} there is room, {found[0]['mm']:g} mm from {here.name}."
    for share in _SMALLER:
        boxes = [body._replace(box=tuple(share * end for end in body.box), pads={}) for body in bodies]
        if found := _search(board, here, boxes, side, "", moved):
            return f"{said} About {_size(boxes[0])} is the largest that fits, {found[0]['mm']:g} mm from {here.name}."
    return said


def _search(
    board: PCBBoard, here: _Place, bodies: Sequence[_Body], side: str, net: str, moved: Optional[PCBFootprint],
) -> List[Dict[str, Any]]:
    sides = "FB" if bodies[0].both_sides else side
    parts, copper = _parts(board, sides, moved), _copper(board, sides)
    outline = _lines(board.outline)
    across, down = (max(size) for size in zip(*(body.half for body in bodies)))
    for reach, step in _WINDOWS:
        room = reach + 3 * step  # the raster can go one step farther, and starts on a whole one
        parts_here, copper_here = (
            [one for one in all_ if one.near(here.middle, room + across, room + down)] for all_ in (parts, copper)
        )
        # First what no part covers, then of that what has no tracks or vias either.
        places: List[Tuple[float, Point, _Body]] = []
        clear: List[Tuple[float, Point, _Body]] = []
        for body in bodies:
            raster = _Raster(here.middle, reach, step, body.half)
            if outline:
                raster.only(outline, _EDGE_MM)
            for one in parts_here:
                raster.area(one.lines, one.gap)
            free = _ranked(raster, body, here, net)
            places += free
            if copper_here:
                for one in copper_here:
                    raster.lines(one.lines, one.gap)
                free = _ranked(raster, body, here, net)
            clear += free
        if places:
            best = _apart_from_each_other(clear)
            chosen = sorted([*_apart_from_each_other(places, best), *best], key=lambda place: place[0])
            described = [_described(place, copper_here) for place in chosen]
            # A place on top of tracks is only of use when it is closer than the first one without.
            first = next((n for n, place in enumerate(described) if "on_top_of" not in place), len(described))
            return described[:first] + [place for place in described[first:] if "on_top_of" not in place][:_PLACES]
    return []


def _parts(board: PCBBoard, sides: str, moved: Optional[PCBFootprint]) -> List[_Obstacle]:
    """Return where no part may be: under other parts, at their pads that go through, and in areas without parts."""
    found = []
    for part in board.footprints:
        if part is moved:
            continue
        found += [(part.courtyard[side], 0.0) for side in sides if side in part.courtyard]
        for pad in part.pads:
            if "thru_hole" in pad.type:
                corners = [(point.x, point.y) for point in pad.corners()[:4]]
                found.append(([[*corners, corners[0]]], _PAD_MM))
    for zone in board.zones:
        if zone.forbids & {"footprints", "pads"} and any(zone.on(f"{side}.Cu") for side in sides):
            found.append((zone.outline, 0.0))
    return [_Obstacle(lines, gap, _around(paths)) for paths, gap in found if (lines := _lines(paths))]


def _copper(board: PCBBoard, sides: str) -> List[_Obstacle]:
    """Return the tracks on *sides* and the vias."""
    lines = [
        *((((track.start.x, track.start.y), (track.end.x, track.end.y)), track.width / 2, "tracks", track.net)
          for track in board.tracks if track.layer[:1] in sides),
        *((((via.position.x, via.position.y),) * 2, via.size / 2, "vias", via.net) for via in board.vias),
    ]
    return [
        _Obstacle([line], half, _around([line]), kind, net) for line, half, kind, net in lines
    ]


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


def _described(place: Tuple[float, Point, _Body], copper: Sequence[_Obstacle]) -> Dict[str, Any]:
    far, (x, y), body = place
    (w, h), (mx, my) = body.half, body.middle
    entry: Dict[str, Any] = {**_at((x - mx, y - my)), "mm": _mm(far)}
    if body.rotation is not None:
        entry["rotation"] = body.rotation
    else:
        entry["size"] = {"width": _mm(2 * w), "height": _mm(2 * h)}
    box = _lines([[(x - w, y - h), (x + w, y - h), (x + w, y + h), (x - w, y + h), (x - w, y - h)]])
    under: Dict[str, List[str]] = {}
    for one in copper:
        if one.near((x, y), w, h) and one.net not in under.get(one.kind, ()) and _gap(box, one.lines) < one.gap - 1e-4:
            under.setdefault(one.kind, []).append(one.net)
    if under:
        entry["on_top_of"] = under
    return entry
