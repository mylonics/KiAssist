"""Joins the copper areas of a net on several layers with many vias, on a grid.

A ground area on the front that hangs on one via is a poor way back for a
current.  Where a via fits is known from the copper as KiCad filled it: a hole
goes only where its whole ring lies in the copper of the net on two layers, and
where it touches nothing on the others.
"""

from __future__ import annotations

import math
from bisect import bisect_left
from collections import Counter
from typing import Any, Collection, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from ..kicad_parser.pcb import PCBBoard
from .board_space import _inside, _lines, _to_line
from .geometry import MM
from .symbol_items import EditError

__all__ = ["stitch_vias"]

Point = Tuple[float, float]
Edge = Tuple[Point, Point]

#: What KiCad takes for a via when no net class says it.
_VIA_MM, _DRILL_MM = 0.6, 0.3
#: From a via to pads and to the copper of other nets when the rules ask for less, and from the edge of its own copper.
_CLEARANCE_MM, _INSIDE_MM = 0.25, 0.05
#: How far apart the vias are when nobody said it: closer where there is no room for a wide grid.
_SPACINGS_MM = (5.0, 2.5, 1.5)
#: Two vias of the net closer than this part of the spacing are one too many.
_TOO_CLOSE = 0.6
_MOST = 1000


def stitch_vias(
    board: Any, read: PCBBoard, net: Any, size: Optional[float], hole: Optional[float], spacing: Optional[float] = None,
    x: Optional[float] = None, y: Optional[float] = None, width: Optional[float] = None, height: Optional[float] = None,
    clearance: float = 0.0,
) -> str:
    """Add vias every *spacing* mm where *net* has copper areas on two or more layers, and return a sentence.

    Args:
        read: The same board as it was read.
        size, hole: Of the vias, in mm.
        x, y, width, height: Only within this rectangle, by its upper left corner.
        clearance: What the rules ask for between a via and the copper of other nets.
    """
    from kipy.board_types import Via
    from kipy.geometry import Vector2

    size, hole = size or _VIA_MM, hole or _DRILL_MM
    clearance = max(clearance, _CLEARANCE_MM)
    spacings = [spacing] if spacing is not None else [wide for wide in _SPACINGS_MM if wide >= size + clearance] or [2 * (size + clearance)]
    spacing = spacings[0]
    for name, value, least in (("spacing", spacing, 0.5), ("diameter", size, 0.2), ("drill", hole, 0.1)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not least <= value <= 100:
            raise EditError(f"{name} must be a number of millimetres from {least:g}.")
    if hole >= size:
        raise EditError("The drill must be smaller than the via.")
    if spacing < size + clearance:
        raise EditError(f"Vias of {size:g} mm need a spacing of at least {size + clearance:g} mm.")
    rectangle = (x, y, width, height)
    if any(value is not None for value in rectangle) and None in rectangle:
        raise EditError("Give x, y, width and height for a part of the board, or none of them.")

    areas = _filled(board, net.name)
    if len(areas) < 2:
        there = f"only on {board.get_layer_name(next(iter(areas)))}" if areas else "on no layer"
        raise EditError(f"{net.name} has a filled copper area {there}. Two are needed to join them: add_zone draws one.")
    edges = {layer: _edges(rings) for layer, rings in areas.items()}
    if None in rectangle:
        points = [point for found in edges.values() for edge in found for point in edge]
        left, top = min(px for px, _ in points), min(py for _, py in points)
        right, bottom = max(px for px, _ in points), max(py for _, py in points)
    else:
        left, top, right, bottom = x, y, x + width, y + height
    names = {layer: board.get_layer_name(layer) for layer in edges}
    places: List[Point] = []
    for spacing in spacings:
        xs, ys = _steps(left, right, spacing, size), _steps(top, bottom, spacing, size)
        if len(xs) * len(ys) > 40 * _MOST:
            raise EditError(f"That would be far too many vias. Use a larger spacing than {spacing:g} mm.")
        copper = {layer: _within(found, xs, ys, size / 2 + _INSIDE_MM) for layer, found in edges.items()}
        spots = {spot for found in copper.values() for spot in found}
        joined = {spot: {layer for layer, found in copper.items() if spot in found} for spot in spots}
        fits = _Room(read, net.name, size / 2, spacing, clearance)
        places = [
            (xs[column], ys[row]) for column, row in sorted(spots, key=lambda spot: (spot[1], spot[0]))
            if len(joined[column, row]) > 1 and fits((xs[column], ys[row]), {_plain(layer) for layer in joined[column, row]})
        ]
        if places:
            break
    if not places:
        raise EditError(
            f"No via of {size:g} mm fits every {spacing:g} mm where {net.name} has copper on two layers. "
            "Use a smaller spacing or smaller vias."
        )
    if len(places) > _MOST:
        raise EditError(f"That would be {len(places)} vias. Use a larger spacing than {spacing:g} mm.")
    vias = []
    for px, py in places:
        via = Via()
        via.position, via.net = Vector2.from_xy(round(px * MM), round(py * MM)), net
        via.diameter, via.drill_diameter = round(size * MM), round(hole * MM)
        vias.append(via)
    board.create_items(vias)
    one = len(places) == 1
    where = "" if None in rectangle else f" within {width:g} x {height:g} mm at {x:g}, {y:g}"
    return (
        f"Join the copper of {net.name} on {' and '.join(names.values())} with {len(places)} via{'' if one else 's'} "
        f"of {round(size, 3):g} mm{'' if one else f', {spacing:g} mm apart'}{where}"
    )


def _plain(layer: Any) -> str:
    from kipy.util.board_layer import canonical_name

    return canonical_name(layer)


def _steps(start: float, stop: float, spacing: float, size: float) -> List[float]:
    """Return places from *start* to *stop*, with the same room at both ends."""
    free = stop - start - size
    if free < 0:
        return []
    count = int(free / spacing)
    first = (start + stop - count * spacing) / 2
    return [round(first + number * spacing, 4) for number in range(count + 1)]


# ----------------------------------------------------------------- copper


def _filled(board: Any, net: str) -> Dict[Any, List[List[Point]]]:
    """Return the outlines of the copper areas of *net* on each layer, as they are with everything on the board now."""
    board.refill_zones(max_poll_seconds=120, poll_interval_seconds=0.05)
    found: Dict[Any, List[List[Point]]] = {}
    for zone in board.get_zones():
        if zone.is_rule_area() or zone.net is None or zone.net.name != net:
            continue
        for layer, polygons in zone.filled_polygons.items():
            for polygon in polygons:
                for ring in (polygon.outline, *polygon.holes):
                    points = [(node.point.x / MM, node.point.y / MM) for node in ring.nodes if node.has_point]
                    if len(points) > 2:
                        found.setdefault(layer, []).append(points)
    return found


def _edges(rings: Iterable[Sequence[Point]]) -> List[Edge]:
    """Return the lines around the copper.  KiCad cuts areas open to reach their holes; such a cut is no edge."""
    count = Counter(tuple(sorted(edge)) for ring in rings for edge in zip(ring, [*ring[1:], ring[0]]) if edge[0] != edge[1])
    return [edge for edge, number in count.items() if number % 2]


def _within(edges: Iterable[Edge], xs: Sequence[float], ys: Sequence[float], room: float) -> Set[Tuple[int, int]]:
    """Return which places, by column and row, are inside *edges* and at least *room* away from them."""
    crossings: Dict[int, List[float]] = {}
    near: Set[Tuple[int, int]] = set()
    for edge in edges:
        (x1, y1), (x2, y2) = edge
        low, high = min(y1, y2), max(y1, y2)
        for row in range(bisect_left(ys, low), bisect_left(ys, high)):
            crossings.setdefault(row, []).append(x1 + (ys[row] - y1) * (x2 - x1) / (y2 - y1))
        columns = range(bisect_left(xs, min(x1, x2) - room), bisect_left(xs, max(x1, x2) + room))
        for row in range(bisect_left(ys, low - room), bisect_left(ys, high + room)):
            near.update((column, row) for column in columns if _to_line((xs[column], ys[row]), edge) < room)
    inside = set()
    for row, found in crossings.items():
        found.sort()
        for start, stop in zip(found[::2], found[1::2]):
            inside.update((column, row) for column in range(bisect_left(xs, start), bisect_left(xs, stop)))
    return inside - near


class _Room:
    """Knows where a via would touch pads, tracks, other vias or an area that does not allow it."""

    def __init__(self, read: PCBBoard, net: str, radius: float, spacing: float, clearance: float) -> None:
        self._net, self._radius, self._layers, self._clearance = net, radius, read.layers, clearance
        self._pads = []
        for part in read.footprints:
            for pad in part.pads:
                corners = [(point.x, point.y) for point in pad.corners()]
                middle = pad.position.x, pad.position.y
                self._pads.append((middle, max(math.dist(middle, corner) for corner in corners), _lines([[*corners[:4], corners[0]]])))
        self._tracks = [track for track in read.tracks if track.net != net]
        self._vias = [
            (via.position.x, via.position.y, max(via.size / 2 + radius + clearance, _TOO_CLOSE * spacing if via.net == net else 0))
            for via in read.vias
        ]
        self._keepouts = [_lines(zone.outline) for zone in read.zones if "vias" in zone.forbids]

    def __call__(self, place: Point, joined: Collection[str]) -> bool:
        """Return if a via fits at *place*, where the copper of its net on the layers *joined* keeps clear of others already."""
        room = self._radius + self._clearance
        if any(math.dist(place, (vx, vy)) < least for vx, vy, least in self._vias):
            return False
        for middle, reach, lines in self._pads:
            if math.dist(place, middle) < reach + room and (_inside(place, lines) or any(_to_line(place, line) < room for line in lines)):
                return False
        for track in self._tracks:
            line = (track.start.x, track.start.y), (track.end.x, track.end.y)
            if track.layer not in joined and _to_line(place, line) < room + track.width / 2:
                return False
        return not any(_inside(place, lines) or any(_to_line(place, line) < self._radius for line in lines) for lines in self._keepouts)
