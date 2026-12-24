"""A board that fits into an enclosure: its edge, holes for the screws and areas to keep free.

Everything is measured the way one measures a box: in millimetres from the
middle of the board, x to the right and y down.  The edge is a polygon with a
radius at each corner.  A boss of the enclosure cuts a notch into it whose
inner corner has the boss as its middle, so the board follows the boss.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .geometry import MM, mm
from .schematic_edits import EditError

Xy = Tuple[float, float]
#: ``("line", from, to)`` or ``("arc", from, middle, to)``
Piece = Tuple[Any, ...]

#: What a milling cutter of 2 mm leaves in a corner that points inwards.
_CUTTER_MM = 1.0
#: A strip of board narrower than this breaks, so a cutout this close to the edge goes through to it.
_STRIP_MM = 3.0
_BOSS_CLEARANCE_MM = 1.0
#: Diameter of a pan head by the size of its screw.
SCREW_HEADS = {"M2": 4.0, "M2.5": 5.0, "M3": 6.0, "M4": 8.0, "M5": 10.0}
HEAD_CLEARANCE_MM = 0.25


def number(entry: Mapping[str, Any], key: str, default: Optional[float] = None, *, least: Optional[float] = None) -> float:
    """Return a length out of *entry*, or say what is wrong with it."""
    value = entry.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise EditError(f"{key} must be a number of millimetres, not {value!r}.")
    if least is not None and value < least:
        raise EditError(f"{key} must be at least {least:g} mm, not {value:g}.")
    return float(value)


def entries(value: Any, name: str, allowed: Iterable[str]) -> List[Mapping[str, Any]]:
    """Return a list of objects that have no other keys than *allowed*."""
    allowed = set(allowed)
    if not isinstance(value, (list, tuple)) or not all(isinstance(entry, Mapping) for entry in value):
        raise EditError(f"{name} must be a list of objects.")
    for entry in value:
        if extra := sorted(set(entry) - allowed):
            raise EditError(f"{name} takes no {extra[0]!r}. Use {', '.join(sorted(allowed))}.")
    return list(value)


# ------------------------------------------------------------- geometry


@dataclass(frozen=True)
class Cut:
    """A part of the board that is taken away, as a box with round inner corners."""

    x: float
    y: float
    half_width: float
    half_height: float
    radius: float
    what: str = ""

    @property
    def is_round(self) -> bool:
        return self.radius == self.half_width == self.half_height


@dataclass(frozen=True)
class Outline:
    pieces: Tuple[Piece, ...]
    holes: Tuple[Tuple[Piece, ...], ...]  #: cutouts inside, that do not reach the edge
    circles: Tuple[Tuple[float, float, float], ...]  #: x, y and radius of round ones


def rounded(corners: Sequence[Tuple[float, float, float]]) -> Tuple[Piece, ...]:
    """Return the edge of a polygon whose corners are ``(x, y, radius)``."""
    corners = [corner for before, corner in zip([corners[-1], *corners], corners) if corner[:2] != before[:2]]
    if len(corners) < 3:
        raise EditError("An outline needs at least three different points.")
    ends: List[Tuple[Xy, Optional[Xy], Xy]] = []
    rooms: List[float] = []
    for before, here, after in zip([corners[-1], *corners], corners, [*corners[1:], corners[0]]):
        (x, y, radius), sides = here, []
        for other in (before, after):
            dx, dy = other[0] - x, other[1] - y
            length = math.hypot(dx, dy)
            sides.append((dx / length, dy / length, length))
        (ax, ay, _), (bx, by, _) = sides
        middle = math.hypot(ax + bx, ay + by)
        if not radius or middle < 1e-9:  # sharp, or no corner at all
            ends.append(((x, y), None, (x, y)))
            rooms.append(0.0)
            continue
        half = math.acos(max(-1.0, min(1.0, ax * bx + ay * by))) / 2
        room = radius / math.tan(half)
        mx, my = (ax + bx) / middle, (ay + by) / middle
        near = radius / math.sin(half) - radius
        ends.append(((x + ax * room, y + ay * room), (x + mx * near, y + my * near), (x + bx * room, y + by * room)))
        rooms.append(room)
    for number_, here in enumerate(corners):
        after = (number_ + 1) % len(corners)
        length = math.hypot(corners[after][0] - here[0], corners[after][1] - here[1])
        if rooms[number_] + rooms[after] > length + 1e-6:
            raise EditError(
                f"The corners at {here[0]:g}, {here[1]:g} and {corners[after][0]:g}, {corners[after][1]:g} are too "
                "close together for their radius."
            )
    pieces: List[Piece] = []
    for (start, middle_, end), (following, _, _) in zip(ends, [*ends[1:], ends[0]]):
        if middle_ is not None:
            pieces.append(("arc", start, middle_, end))
        if math.dist(end, following) > 1e-6:
            pieces.append(("line", end, following))
    return tuple(pieces)


def outline_with_cuts(width: float, height: float, radius: float, cuts: Sequence[Cut]) -> Outline:
    """Return the edge of a board with round corners, less *cuts*."""
    w, h = width / 2, height / 2
    strip = max(_STRIP_MM, radius + _CUTTER_MM)
    corners: Dict[Tuple[int, int], Cut] = {}
    sides: Dict[Tuple[int, int], List[Cut]] = {}
    inside: List[Cut] = []
    for cut in cuts:
        if abs(cut.x) - cut.half_width >= w or abs(cut.y) - cut.half_height >= h:
            continue  # beside the board
        right, down = (1 if value >= 0 else -1 for value in (cut.x, cut.y))
        at_side = w - (abs(cut.x) + cut.half_width) < strip
        at_end = h - (abs(cut.y) + cut.half_height) < strip
        if at_side and at_end:
            if (right, down) in corners:
                raise EditError(f"Two cutouts are at the same corner, one at {cut.x:g}, {cut.y:g}.")
            corners[right, down] = cut
        elif at_side or at_end:
            sides.setdefault((right, 0) if at_side else (0, down), []).append(cut)
        else:
            inside.append(cut)

    def corner(right: int, down: int) -> List[Tuple[float, float, float]]:
        """The corner points, on the way around clockwise as seen on the screen."""
        cut = corners.get((right, down))
        if cut is None:
            return [(right * w, down * h, radius)]
        x, y = cut.x - right * cut.half_width, cut.y - down * cut.half_height
        if x * right <= -w or y * down <= -h:
            raise EditError(f"The cutout at {cut.x:g}, {cut.y:g} leaves nothing of that side of the board.")
        deep = min(abs(right * w - x), abs(down * h - y))
        outer = min(_CUTTER_MM, deep / 2)
        points = [(right * w, y, outer), (x, y, min(cut.radius, deep - outer)), (x, down * h, outer)]
        # Clockwise from the upper left: that corner and the lower right one are met from the side.
        return points if right == down else points[::-1]

    def side(right: int, down: int) -> List[Tuple[float, float, float]]:
        points: List[Tuple[float, float, float]] = []
        order = {(0, -1): lambda c: c.x, (1, 0): lambda c: c.y, (0, 1): lambda c: -c.x, (-1, 0): lambda c: -c.y}
        for cut in sorted(sides.get((right, down), []), key=order[right, down]):
            left_x, right_x = cut.x - cut.half_width, cut.x + cut.half_width
            top_y, low_y = cut.y - cut.half_height, cut.y + cut.half_height
            if down:
                deep, edge = (low_y if down < 0 else top_y), down * h
                outer = min(_CUTTER_MM, abs(edge - deep) / 2)
                inner = min(cut.radius, abs(edge - deep) - outer)
                points += [
                    (first, edge, outer) if place == edge else (first, place, inner)
                    for first, place in ((left_x, edge), (left_x, deep), (right_x, deep), (right_x, edge))[::1 if down < 0 else -1]
                ]
            else:
                deep, edge = (left_x if right > 0 else right_x), right * w
                outer = min(_CUTTER_MM, abs(edge - deep) / 2)
                inner = min(cut.radius, abs(edge - deep) - outer)
                points += [
                    (place, second, outer) if place == edge else (place, second, inner)
                    for place, second in ((edge, top_y), (deep, top_y), (deep, low_y), (edge, low_y))[::1 if right > 0 else -1]
                ]
        return points

    path = [
        *corner(-1, -1), *side(0, -1), *corner(1, -1), *side(1, 0),
        *corner(1, 1), *side(0, 1), *corner(-1, 1), *side(-1, 0),
    ]
    _check_order(path)
    return Outline(
        rounded(path),
        tuple(rounded([
            (cut.x + dx * cut.half_width, cut.y + dy * cut.half_height, cut.radius)
            for dx, dy in ((-1, -1), (1, -1), (1, 1), (-1, 1))
        ]) for cut in inside if not cut.is_round),
        tuple((cut.x, cut.y, cut.radius) for cut in inside if cut.is_round),
    )


def _check_order(path: Sequence[Tuple[float, float, float]]) -> None:
    """Refuse a path that crosses itself, because two cutouts reach into each other."""
    lines = list(zip(path, [*path[1:], path[0]]))
    for first, (a, b) in enumerate(lines):
        for second in range(first + 2, len(lines)):
            if first == 0 and second == len(lines) - 1:
                continue
            c, d = lines[second]
            if (
                min(a[0], b[0]) < max(c[0], d[0]) and min(c[0], d[0]) < max(a[0], b[0])
                and min(a[1], b[1]) <= max(c[1], d[1]) and min(c[1], d[1]) <= max(a[1], b[1])
            ) or (
                min(a[1], b[1]) < max(c[1], d[1]) and min(c[1], d[1]) < max(a[1], b[1])
                and min(a[0], b[0]) <= max(c[0], d[0]) and min(c[0], d[0]) <= max(a[0], b[0])
            ):
                raise EditError(f"Two cutouts reach into each other near {c[0]:g}, {c[1]:g}.")


# ------------------------------------------------------------ on a board


def draw_edge(board: Any, outline: Outline, at: Tuple[int, int], width: int) -> None:
    """Draw *outline* on the layer of the board's edge, with its middle *at* a place."""
    from kipy.board_types import BoardArc, BoardCircle, BoardSegment
    from kipy.geometry import Vector2
    from kipy.proto.board.board_types_pb2 import BoardLayer

    def place(point: Xy) -> Any:
        return Vector2.from_xy(at[0] + round(point[0] * MM), at[1] + round(point[1] * MM))

    shapes = []
    for path in (outline.pieces, *outline.holes):
        for piece in path:
            shape = BoardArc() if piece[0] == "arc" else BoardSegment()
            shape.start, shape.end = place(piece[1]), place(piece[-1])
            if piece[0] == "arc":
                shape.mid = place(piece[2])
            shapes.append(shape)
    for x, y, radius in outline.circles:
        circle = BoardCircle()
        circle.center, circle.radius_point = place((x, y)), place((x + radius, y))
        shapes.append(circle)
    for shape in shapes:
        shape.layer = BoardLayer.BL_Edge_Cuts
        shape.attributes.stroke.width = width
    board.create_items(shapes)


def cuts_of(cutouts: Any) -> List[Cut]:
    """Read the ``cutouts`` of an edit: round ones with a diameter, others with width and height."""
    found = []
    for entry in entries(cutouts, "cutouts", ("x", "y", "diameter", "clearance", "width", "height", "radius", "what")):
        x, y, what = number(entry, "x"), number(entry, "y"), str(entry.get("what") or "")
        if "diameter" in entry:
            if "width" in entry or "height" in entry:
                raise EditError("Give a cutout either a diameter, or width and height.")
            half = number(entry, "diameter", least=0.1) / 2 + number(entry, "clearance", _BOSS_CLEARANCE_MM, least=0)
            found.append(Cut(x, y, half, half, half, what))
            continue
        gap = number(entry, "clearance", 0, least=0)
        w, h = (number(entry, key, least=0.1) / 2 + gap for key in ("width", "height"))
        radius = number(entry, "radius", min(_CUTTER_MM, w, h), least=0)
        if radius > min(w, h):
            raise EditError(f"The radius of a cutout must not be more than half its shorter side, {min(w, h):g} mm.")
        found.append(Cut(x, y, w, h, radius, what))
    return found


def described(outline: Outline, cuts: Sequence[Cut]) -> str:
    """Return what the cutouts became, in words."""
    if not cuts:
        return ""
    inside = len(outline.holes) + len(outline.circles)
    names = sorted({cut.what for cut in cuts if cut.what})
    about = f" ({', '.join(names)})" if names else ""
    return f" with {len(cuts)} cutout{'s' if len(cuts) > 1 else ''}{about}" + (f", {inside} of them inside the board" if inside else "")


def circle_points(x: float, y: float, radius: float, count: int = 32) -> List[Xy]:
    """Return a polygon around a circle, which it touches from outside."""
    outer = radius / math.cos(math.pi / count)
    return [
        (x + outer * math.cos(2 * math.pi * step / count), y + outer * math.sin(2 * math.pi * step / count))
        for step in range(count)
    ]


def shown_place(at: Tuple[int, int]) -> str:
    return f"{mm(at[0]):g}, {mm(at[1]):g}"
