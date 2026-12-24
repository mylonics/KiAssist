"""The outline, the mounting holes and the copper areas of a board.

Like the edits in :mod:`~kiassist_utils.kicad.board_edits`, each function
changes a board that is open through the API and returns a sentence about it.
Positions are in millimetres from the corner of the page.
"""

from __future__ import annotations

import re
from statistics import median
from typing import Any, List, Optional, Sequence, Tuple

from .geometry import MM, Box, item_box, mm
from .schematic_edits import EditError

#: Size of the screw: the footprint, and how far from the edges its head fits.
_HOLES = {
    "M2": ("MountingHole:MountingHole_2.2mm_M2", 3.0),
    "M2.5": ("MountingHole:MountingHole_2.7mm_M2.5", 3.5),
    "M3": ("MountingHole:MountingHole_3.2mm_M3", 4.0),
    "M4": ("MountingHole:MountingHole_4.3mm_M4", 5.0),
    "M5": ("MountingHole:MountingHole_5.3mm_M5", 6.0),
}
#: What KiCad's own dialogs start with.
_LINE_MM = 0.05
_ZONE_CLEARANCE_MM = 0.5
_ZONE_MIN_WIDTH_MM = 0.25
_THERMAL_MM = 0.5


def _nm(value: Any, name: str) -> int:
    try:
        return round(float(value) * MM)
    except (TypeError, ValueError):
        raise EditError(f"{name} must be a number of millimetres, not {value!r}.") from None


def _outline_shapes(board: Any) -> List[Any]:
    from kipy.proto.board.board_types_pb2 import BoardLayer

    return [shape for shape in board.get_shapes() if shape.layer == BoardLayer.BL_Edge_Cuts]


def _outline_box(shapes: Sequence[Any]) -> Optional[Box]:
    area = None
    for shape in shapes:
        if (box := item_box(shape)) is not None:
            area = box.joined(area)
    return area


def _reference(footprint: Any) -> str:
    return footprint.reference_field.text.value


# --------------------------------------------------------------- outline


def add_outline(
    board: Any, width: float, height: float, x: Optional[float] = None, y: Optional[float] = None,
    corner_radius: float = 0, replace: bool = False, notes: Optional[List[str]] = None,
) -> str:
    """Draw a rectangular board edge.

    Args:
        x, y:    Its top left corner.  Without them it goes around the middle of the parts.
        replace: Remove the outline that is there, with its cutouts.
        notes:   Gets what the user should know besides the sentence returned.
    """
    from kipy.board_types import BoardRectangle
    from kipy.geometry import Vector2
    from kipy.proto.board.board_types_pb2 import BoardLayer

    wide, high, radius = _nm(width, "width"), _nm(height, "height"), _nm(corner_radius, "corner_radius")
    if min(wide, high) <= 0:
        raise EditError("width and height must be more than 0.")
    if not 0 <= radius <= min(wide, high) // 2:
        raise EditError(f"corner_radius must be from 0 to {mm(min(wide, high) // 2):g}, half the shorter side.")
    if (x is None) != (y is None):
        raise EditError("Give both x and y of the top left corner, or neither.")
    old = _outline_shapes(board)
    if old and not replace:
        box = _outline_box(old)
        raise EditError(
            f"The board already has an outline, {_size(box)} at {mm(box.left):g}, {mm(box.top):g}. "
            "Use replace to draw another one instead."
        )

    parts = [(_reference(f), box) for f in board.get_footprints() if (box := item_box(f)) is not None]
    if x is not None:
        left, top = _nm(x, "x"), _nm(y, "y")
    elif parts:
        # Whole millimetres are easier to go on with.
        left = round((_middle([(box.left, box.right) for _, box in parts], wide) - wide / 2) / MM) * MM
        top = round((_middle([(box.top, box.bottom) for _, box in parts], high) - high / 2) / MM) * MM
    else:
        left = top = 50 * MM
    edge = Box(left, top, left + wide, top + high)

    if old:
        board.remove_items(old)
    shape = BoardRectangle()
    shape.layer = BoardLayer.BL_Edge_Cuts
    shape.top_left, shape.bottom_right = Vector2.from_xy(edge.left, edge.top), Vector2.from_xy(edge.right, edge.bottom)
    # kipy has no property for the radius.
    shape.proto.shape.rectangle.corner_radius.value_nm = radius
    shape.attributes.stroke.width = round(_LINE_MM * MM)
    board.create_items(shape)

    outside = sorted(name or "a part without a reference" for name, box in parts if not edge.contains(box))
    if outside and notes is not None:
        more = f" and {len(outside) - 20} more" if len(outside) > 20 else ""
        notes.append(f"Not completely inside the outline: {', '.join(outside[:20])}{more}.")
    rounded = f" with {mm(radius):g} mm round corners" if radius else ""
    verb = "Replace the board outline by one of" if old else "Draw a board outline of"
    return f"{verb} {_size(edge)}{rounded} at {mm(left):g}, {mm(top):g}"


def _middle(spans: Sequence[Tuple[int, int]], room: int) -> float:
    """Return the middle of all parts, or of most when they do not fit in *room*."""
    first, last = min(start for start, _ in spans), max(end for _, end in spans)
    if last - first <= room:
        return (first + last) / 2
    # A few parts are often still beside the board.
    return median((start + end) / 2 for start, end in spans)


def _size(box: Box) -> str:
    return f"{mm(box.right - box.left):g} x {mm(box.bottom - box.top):g} mm"


# ---------------------------------------------------------------- holes


def _corners(board: Any) -> Box:
    """Return the outline of a board that has four right corners."""
    from kipy.board_types import BoardRectangle, BoardSegment

    shapes = _outline_shapes(board)
    box = _outline_box(shapes)
    if box is None:
        raise EditError("The board has no outline yet. Draw it first, or give the positions of the holes.")
    if any(isinstance(shape, BoardRectangle) and item_box(shape) == box for shape in shapes):
        return box
    ends = {(p.x, p.y) for s in shapes if isinstance(s, BoardSegment) for p in (s.start, s.end)}
    if not {(cx, cy) for cx in (box.left, box.right) for cy in (box.top, box.bottom)} <= ends:
        raise EditError("The board is not a plain rectangle. Give the positions of the holes.")
    return box


def add_mounting_holes(
    board: Any, screw: str = "M3", positions: Sequence[Any] = (), inset: Optional[float] = None,
) -> str:
    """Add holes for screws, one in each corner unless *positions* says where.

    Args:
        positions: ``[x, y]`` of each hole.
        inset:     From the edges to the middle of a hole in a corner.
    """
    from kipy.errors import ApiError
    from kipy.geometry import Angle, Vector2
    from kipy.proto.board.board_types_pb2 import BoardLayer

    if screw not in _HOLES:
        raise EditError(f"There is no hole for {screw!r}. Use one of {', '.join(_HOLES)}.")
    lib_id, room = _HOLES[screw]
    if positions:
        try:
            places = [(_nm(px, "x"), _nm(py, "y")) for px, py in positions]
        except (TypeError, ValueError):
            raise EditError("positions must be a list of [x, y] in millimetres.") from None
    else:
        edge = _corners(board)
        by = _nm(room if inset is None else inset, "inset")
        if not 0 < 2 * by < min(edge.right - edge.left, edge.bottom - edge.top):
            raise EditError(f"Four holes {mm(by):g} mm from the edges do not fit on a board of {_size(edge)}.")
        near = edge.grown(-by)
        places = [(px, py) for py in (near.top, near.bottom) for px in (near.left, near.right)]

    used = [int(m[1]) for f in board.get_footprints() if (m := re.fullmatch(r"H(\d+)", _reference(f)))]
    names = [f"H{number}" for number in range(max(used, default=0) + 1, max(used, default=0) + 1 + len(places))]
    for name, place in zip(names, places):
        try:
            hole = board.place_footprint_from_library(
                lib_id, Vector2.from_xy(*place), Angle.from_degrees(0), BoardLayer.BL_F_Cu,
            )
        except ApiError as exc:
            raise EditError(
                f"The footprint {lib_id} was not found. KiCad's footprint libraries are needed for it."
            ) from exc
        field = hole.reference_field
        text = field.text
        text.value = name
        field.text = text
        field.visible = False
        hole.reference_field = field
        # Else an update from the schematic removes the hole.
        hole.attributes.not_in_schematic = True
        board.update_items(hole)
    at = "; ".join(f"{mm(px):g}, {mm(py):g}" for px, py in places)
    return f"Add {len(places)} {screw} mounting hole{'s' if len(places) > 1 else ''} ({', '.join(names)}) at {at}"


# ---------------------------------------------------------------- zones


def add_zone(
    board: Any, net: Any, layers: Sequence[int], points: Sequence[Any] = (), clearance: Optional[float] = None,
    min_width: Optional[float] = None, solid: bool = False, priority: Optional[int] = None,
) -> str:
    """Add a copper area.  KiCad has to fill the zones afterwards.

    Args:
        net:       The ``kipy`` net it is on.
        layers:    Copper layers, by their number in ``kipy``.
        points:    Corners, each ``[x, y]``.  Without them it covers the whole board.
        clearance: To other nets.  A larger one in the rules of a net wins.
        solid:     Join pads all around, not with thermal spokes.
        priority:  Of two zones in one place, the higher one gets the copper.
    """
    from kipy.board_types import Zone
    from kipy.geometry import PolygonWithHoles, PolyLine, PolyLineNode
    from kipy.proto.board.board_types_pb2 import IslandRemovalMode, ZoneConnectionStyle, ZoneType

    if not layers:
        raise EditError("Give at least one copper layer.")
    if points:
        try:
            corners = [(_nm(px, "x"), _nm(py, "y")) for px, py in points]
        except (TypeError, ValueError):
            raise EditError("points must be a list of [x, y] in millimetres.") from None
        if len(set(corners)) < 3:
            raise EditError("A zone needs at least three different points.")
        box = Box.around(corners)
    else:
        box = _outline_box(_outline_shapes(board))
        if box is None:
            raise EditError("The board has no outline yet. Draw it first, or give the points of the zone.")
        # KiCad keeps the copper inside the outline, whatever its shape.
        corners = [(box.left, box.top), (box.right, box.top), (box.right, box.bottom), (box.left, box.bottom)]
    gap = _nm(_ZONE_CLEARANCE_MM if clearance is None else clearance, "clearance")
    thinnest = _nm(_ZONE_MIN_WIDTH_MM if min_width is None else min_width, "min_width")
    if gap < 0 or thinnest <= 0:
        raise EditError("clearance must be 0 or more, and min_width more than 0.")
    if priority is None:
        priority = _free_priority(board, box, layers)
    elif not isinstance(priority, int) or priority < 0:
        raise EditError("priority must be a whole number from 0.")

    line = PolyLine()
    for px, py in corners:
        line.append(PolyLineNode.from_xy(px, py))
    line.closed = True
    outline = PolygonWithHoles()
    outline.outline = line
    zone = Zone()
    zone.type = ZoneType.ZT_COPPER
    zone.layers = list(dict.fromkeys(layers))
    zone.outline = outline
    zone.net = net
    zone.name = net.name.rsplit("/", 1)[-1]
    zone.priority = priority
    zone.clearance = gap
    zone.min_thickness = thinnest
    zone.island_mode = IslandRemovalMode.IRM_ALWAYS
    # Left out, KiCad takes gap and width of the spokes as 0.
    zone.connection.zone_connection = ZoneConnectionStyle.ZCS_FULL if solid else ZoneConnectionStyle.ZCS_THERMAL
    zone.connection.thermal_spokes.gap = zone.connection.thermal_spokes.width = round(_THERMAL_MM * MM)
    board.create_items(zone)

    where = "over the whole board"
    if points:
        where = f"with {len(corners)} corners in {_size(box)} at {mm(box.left):g}, {mm(box.top):g}"
    names = ", ".join(board.get_layer_name(layer) for layer in zone.layers)
    rank = f", with priority {priority}" if priority else ""
    return f"Add a copper zone for {net.name} on {names} {where}{rank}"


def _free_priority(board: Any, box: Box, layers: Sequence[int]) -> int:
    """Return a priority that puts a new zone above those it lies in."""
    under: List[int] = []
    for zone in board.get_zones():
        if zone.is_rule_area() or not set(zone.layers) & set(layers):
            continue
        other = item_box(zone)
        if other is None or not other.overlaps(box):
            continue
        if box.contains(other):
            raise EditError(
                f"This zone covers the zone {zone.name or zone.net.name} (id {zone.id.value}), which would get no "
                "copper. Remove that one and add it again after this one, or give priority."
            )
        under.append(zone.priority)
    return max(under, default=-1) + 1
