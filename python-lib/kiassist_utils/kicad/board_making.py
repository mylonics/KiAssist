"""The outline, the mounting holes and the copper areas of a board.

Like the edits in :mod:`~kiassist_utils.kicad.board_edits`, each function
changes a board that is open through the API and returns a sentence about it.
Positions are in millimetres from the corner of the page.
"""

from __future__ import annotations

import re
from statistics import median
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from .enclosure import (
    HEAD_CLEARANCE_MM, SCREW_HEADS, Outline, circle_points, cuts_of, described, draw_edge, entries, number,
    outline_with_cuts, rounded, shown_place,
)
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
#: An area that covers this much of another one is in the same place.
_NEARLY_ALL = 0.8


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
    board: Any, width: Optional[float] = None, height: Optional[float] = None, x: Optional[float] = None,
    y: Optional[float] = None, corner_radius: float = 0, replace: bool = False, points: Sequence[Any] = (),
) -> str:
    """Draw a board edge: a rectangle, or a polygon with *points*.

    Args:
        x, y:    Top left corner of a rectangle.  Without them it goes around the middle of the parts, if that is on the page.
        replace: Remove the outline that is there, with its cutouts.
        points:  Corners, each ``[x, y]``.
    """
    from kipy.board_types import BoardRectangle
    from kipy.geometry import Vector2
    from kipy.proto.board.board_types_pb2 import BoardLayer

    if points:
        if not (width is height is x is y is None):
            raise EditError("Give either points, or width and height.")
        return _add_polygon(board, points, corner_radius, replace)
    if width is None or height is None:
        raise EditError("Give width and height, or points.")
    wide, high, radius = _nm(width, "width"), _nm(height, "height"), _nm(corner_radius, "corner_radius")
    if min(wide, high) <= 0:
        raise EditError("width and height must be more than 0.")
    if not 0 <= radius <= min(wide, high) // 2:
        raise EditError(f"corner_radius must be from 0 to {mm(min(wide, high) // 2):g}, half the shorter side.")
    if (x is None) != (y is None):
        raise EditError("Give both x and y of the top left corner, or neither.")
    old = _old_outline(board, replace)
    if x is not None:
        left, top = _nm(x, "x"), _nm(y, "y")
    else:
        middle = _middle_of_parts(board, wide, high)
        left, top = middle[0] - wide // 2, middle[1] - high // 2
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
    rounded_ = f" with {mm(radius):g} mm round corners" if radius else ""
    verb = "Replace the board outline by one of" if old else "Draw a board outline of"
    return f"{verb} {_size(edge)}{rounded_} at {mm(left):g}, {mm(top):g}"


def _add_polygon(board: Any, points: Sequence[Any], radius: float, replace: bool) -> str:
    corners = _corners_from(points)
    if _crosses_itself(corners):
        raise EditError("The outline crosses itself. Give the points in order, along the edge.")
    path = rounded([(mm(px), mm(py), number({"corner_radius": radius}, "corner_radius", least=0)) for px, py in corners])
    old = _old_outline(board, replace)
    if old:
        board.remove_items(old)
    draw_edge(board, Outline(path, (), ()), (0, 0), round(_LINE_MM * MM))
    box = Box.around(corners)
    verb = "Replace the board outline by one" if old else "Draw a board outline"
    return f"{verb} with {len(corners)} corners in {_size(box)} at {mm(box.left):g}, {mm(box.top):g}"


def _corners_from(points: Sequence[Any]) -> List[Tuple[int, int]]:
    try:
        corners = [(_nm(px, "x"), _nm(py, "y")) for px, py in points]
    except (TypeError, ValueError):
        raise EditError("points must be a list of [x, y] in millimetres.") from None
    if len(set(corners)) < 3:
        raise EditError("At least three different points are needed.")
    return corners


def _crosses_itself(corners: Sequence[Tuple[int, int]]) -> bool:
    def side(a: Tuple[int, int], b: Tuple[int, int], c: Tuple[int, int]) -> int:
        value = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        return (value > 0) - (value < 0)

    lines = list(zip(corners, [*corners[1:], corners[0]]))
    return any(
        side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0
        for first, (a, b) in enumerate(lines) for c, d in lines[first + 1:]
    )


def _old_outline(board: Any, replace: bool) -> List[Any]:
    """Return the outline to replace, or refuse when there is one that was not mentioned."""
    old = _outline_shapes(board)
    if old and not replace:
        box = _outline_box(old)
        raise EditError(
            f"The board already has an outline, {_size(box)} at {mm(box.left):g}, {mm(box.top):g}. "
            "Use replace to draw another one instead."
        )
    return old


def _part_boxes(board: Any) -> List[Tuple[str, Box]]:
    return [(_reference(f), box) for f in board.get_footprints() if (box := item_box(f)) is not None]


def _middle_of_parts(board: Any, wide: int, high: int) -> Tuple[int, int]:
    """Return where the middle of a board of this size belongs, so that its corner is at whole millimetres."""
    parts, usual = _part_boxes(board), (50 * MM + wide // 2, 50 * MM + high // 2)
    if not parts:
        return usual
    left = round((_middle([(box.left, box.right) for _, box in parts], wide) - wide / 2) / MM) * MM
    top = round((_middle([(box.top, box.bottom) for _, box in parts], high) - high / 2) / MM) * MM
    # Parts that just came from the schematic lie at the corner of the page, and the board would not be on it.
    return (left + wide // 2, top + high // 2) if min(left, top) >= 0 else usual


def parts_outside(board: Any) -> str:
    """Say which parts are not completely inside the outline, or return ``""``."""
    edge = _outline_box(_outline_shapes(board))
    outside = sorted(
        name or "a part without a reference" for name, box in _part_boxes(board) if edge and not edge.contains(box)
    )
    more = f" and {len(outside) - 20} more" if len(outside) > 20 else ""
    return f"Not completely inside the outline: {', '.join(outside[:20])}{more}." if outside else ""


def fit_enclosure(
    board: Any, width: float, height: float, corner_radius: float = 0, x: Optional[float] = None,
    y: Optional[float] = None, cutouts: Any = (), screws: Any = (), keepouts: Any = (), replace: bool = False,
    notes: Optional[List[str]] = None,
) -> str:
    """Draw the edge of a board for an enclosure, with holes for its screws and areas to keep free.

    Everything but *x* and *y* is measured from the middle of the board, x to
    the right and y down.

    Args:
        x, y:     Where the middle of the board is on the page.  Without them it is the middle of the parts.
        cutouts:  What the board has to leave free: bosses with x, y, diameter and [clearance], or x, y, width
                  and height with [radius].  One at a corner or an edge becomes a notch.
        screws:   Holes with x, y and screw, and [head], the diameter of its head.  No copper goes under a head.
        keepouts: Areas without parts and copper: x, y, and diameter or width and height, [side, what].
    """
    if (x is None) != (y is None):
        raise EditError("Give both x and y of the middle of the board, or neither.")
    size = {"width": width, "height": height, "corner_radius": corner_radius}
    wide, high = number(size, "width", least=1), number(size, "height", least=1)
    radius = number(size, "corner_radius", least=0)
    if radius > min(wide, high) / 2:
        raise EditError(f"corner_radius must be from 0 to {min(wide, high) / 2:g}, half the shorter side.")
    cuts = cuts_of(cutouts)
    outline = outline_with_cuts(wide, high, radius, cuts)
    holes = entries(screws, "screws", ("x", "y", "screw", "head"))
    areas = entries(keepouts, "keepouts", ("x", "y", "diameter", "width", "height", "side", "what"))
    old = _old_outline(board, replace)
    at = (_nm(x, "x"), _nm(y, "y")) if x is not None else _middle_of_parts(board, _nm(wide, "width"), _nm(high, "height"))
    if old:
        board.remove_items(old)
    draw_edge(board, outline, at, round(_LINE_MM * MM))

    def absolute(px: float, py: float) -> List[float]:
        return [mm(at[0]) + px, mm(at[1]) + py]

    said = [f"{'Replace the board outline by one' if old else 'Draw a board outline'} of {wide:g} x {high:g} mm around "
            f"{shown_place(at)}{described(outline, cuts)}"]
    by_screw: Dict[str, List[List[float]]] = {}
    for hole in holes:
        by_screw.setdefault(str(hole.get("screw") or "M3"), []).append(absolute(number(hole, "x"), number(hole, "y")))
    for screw, places in by_screw.items():
        said.append(add_mounting_holes(board, screw, places).removeprefix("Add "))
    for hole in holes:
        head = number(hole, "head", SCREW_HEADS[str(hole.get("screw") or "M3")], least=0) / 2 + HEAD_CLEARANCE_MM
        add_keepout(
            board, points=circle_points(*absolute(number(hole, "x"), number(hole, "y")), head), layers=["F.Cu"],
            no=("copper", "tracks", "vias"), name="screw head",
        )
    for area in areas:
        side = area.get("side", "both")
        if side not in ("front", "back", "both"):
            raise EditError("The side of a keepout must be front, back or both.")
        px, py = absolute(number(area, "x"), number(area, "y"))
        layers = {"front": ["F.Cu"], "back": ["B.Cu"]}.get(side, ["F.Cu", "B.Cu"])
        name = str(area.get("what") or "enclosure")
        if "diameter" in area:
            add_keepout(board, points=circle_points(px, py, number(area, "diameter", least=0.1) / 2), layers=layers, name=name)
        else:
            w, h = number(area, "width", least=0.1), number(area, "height", least=0.1)
            add_keepout(board, x=px - w / 2, y=py - h / 2, width=w, height=h, layers=layers, name=name)
    if areas:
        said.append(f"{len(areas)} area{'s' if len(areas) > 1 else ''} to keep free")
    if notes is not None:
        notes.append(
            "The height of the parts is not checked against the enclosure. Print the board in its real size and lay it "
            "into the box before you order."
        )
    return ", ".join(said)


# --------------------------------------------------------------- keepouts

_KEEP_OUT = ("tracks", "vias", "copper", "pads", "footprints")


def add_keepout(
    board: Any, points: Sequence[Any] = (), x: Optional[float] = None, y: Optional[float] = None,
    width: Optional[float] = None, height: Optional[float] = None, layers: Sequence[str] = (),
    no: Sequence[str] = _KEEP_OUT, name: str = "",
) -> str:
    """Add an area that the design rules check keeps free.

    Args:
        points: Its corners, each ``[x, y]``.  Or a box with x, y (its top left corner), width and height.
        layers: Copper layers, all by default.
        no:     What must not be there: some of tracks, vias, copper (areas), pads and footprints.
    """
    from kipy.board_types import RuleAreaSettings, Zone
    from kipy.proto.board.board_types_pb2 import ZoneType
    from kipy.util.board_layer import canonical_name, is_copper_layer

    if points:
        corners = _corners_from(points)
    elif None not in (x, y, width, height):
        left, top, wide, high = _nm(x, "x"), _nm(y, "y"), _nm(width, "width"), _nm(height, "height")
        if min(wide, high) <= 0:
            raise EditError("width and height must be more than 0.")
        corners = [(left, top), (left + wide, top), (left + wide, top + high), (left, top + high)]
    else:
        raise EditError("Give the points of the area, or x, y, width and height.")
    kinds = [no] if isinstance(no, str) else list(no)
    if not kinds or (unknown := [kind for kind in kinds if kind not in _KEEP_OUT]):
        raise EditError(f"no must be some of {', '.join(_KEEP_OUT)}." + (f" There is no {unknown[0]!r}." if kinds else ""))
    there = {canonical_name(layer): layer for layer in board.get_enabled_layers() if is_copper_layer(layer)}
    names = [layers] if isinstance(layers, str) else list(layers) or list(there)
    if missing := [one for one in names if one not in there]:
        raise EditError(f"There is no copper layer {missing[0]!r}. Use some of {', '.join(there)}.")

    settings = RuleAreaSettings()
    for kind in _KEEP_OUT:
        setattr(settings, f"keepout_{kind}", kind in kinds)
    zone = Zone()
    zone.type = ZoneType.ZT_RULE_AREA
    zone.layers = [there[one] for one in names]
    zone.outline = _polygon(corners)
    zone.name = name
    zone.rule_area_settings = settings
    board.create_items(zone)
    box = Box.around(corners)
    called = f" {name}" if name else ""
    where = "all copper layers" if len(names) == len(there) else ", ".join(names)
    return f"Keep the area{called}, {_size(box)} at {mm(box.left):g}, {mm(box.top):g}, free of {', '.join(kinds)} on {where}"


def _polygon(corners: Sequence[Tuple[int, int]]) -> Any:
    from kipy.geometry import PolygonWithHoles, PolyLine, PolyLineNode

    line = PolyLine()
    for px, py in corners:
        line.append(PolyLineNode.from_xy(px, py))
    line.closed = True
    polygon = PolygonWithHoles()
    polygon.outline = line
    return polygon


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
    board: Any, screw: str = "", positions: Sequence[Any] = (), inset: Optional[float] = None, diameter: Optional[float] = None,
) -> str:
    """Add holes for screws, one in each corner unless *positions* says where.

    Args:
        diameter:  Of the holes, instead of the screw that goes through.
        positions: ``[x, y]`` of each hole.
        inset:     From the edges to the middle of a hole in a corner.
    """
    from kipy.errors import ApiError
    from kipy.geometry import Angle, Vector2
    from kipy.proto.board.board_types_pb2 import BoardLayer

    screw = str(screw).strip().upper() or "M3"
    if diameter is not None:
        holes = {name: float(re.search(r"_([\d.]+)mm", lib_id)[1]) for name, (lib_id, _) in _HOLES.items()}
        screw = next((name for name, hole in holes.items() if abs(hole - diameter) < 0.15), "")
        if not screw:
            known = ", ".join(f"{hole:g} ({name})" for name, hole in holes.items())
            raise EditError(f"There is no hole of {diameter:g} mm. Use one of {known}.")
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
    from kipy.proto.board.board_types_pb2 import IslandRemovalMode, ZoneConnectionStyle, ZoneType

    if not layers:
        raise EditError("Give at least one copper layer.")
    if points:
        corners = _corners_from(points)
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
    covered: List[Any] = []
    has_one: List[int] = []
    if priority is None:
        layers, has_one = _without_an_area(board, box, layers, net)
        priority, covered = _free_priority(board, box, layers)
    elif not isinstance(priority, int) or priority < 0:
        raise EditError("priority must be a whole number from 0.")

    zone = Zone()
    zone.type = ZoneType.ZT_COPPER
    zone.layers = list(dict.fromkeys(layers))
    zone.outline = _polygon(corners)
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
    if covered:
        board.update_items(covered)

    where = "over the whole board"
    if points:
        where = f"with {len(corners)} corners in {_size(box)} at {mm(box.left):g}, {mm(box.top):g}"
    names = ", ".join(board.get_layer_name(layer) for layer in zone.layers)
    rank = f", with priority {priority}" if priority else ""
    if covered:
        inside = list(dict.fromkeys(_zone_name(one) for one in covered))
        rank += f", below {'the zone' if len(inside) == 1 else 'the zones'} {', '.join(inside)}, which {'gets' if len(covered) == 1 else 'get'} a higher priority"
    if has_one:
        rank += f"; on {', '.join(board.get_layer_name(layer) for layer in has_one)} it has one already"
    return f"Add a copper zone for {net.name} on {names} {where}{rank}"


def _zone_name(zone: Any) -> str:
    return zone.name or (zone.net.name if zone.net else "") or "without a net"


def _areas(board: Any, layers: Sequence[int]) -> Iterator[Tuple[Any, Box]]:
    """Return the copper areas on *layers* and what is around them."""
    from kipy.proto.board.board_types_pb2 import ZoneType

    for zone in board.get_zones():
        if zone.type == ZoneType.ZT_COPPER and set(zone.layers) & set(layers) and (box := item_box(zone)):
            yield zone, box


def _is_most_of(box: Box, other: Box) -> bool:
    """True when *other* covers nearly all of *box*."""
    if not other.overlaps(box):
        return False
    both = other.common(box)
    return (both.right - both.left) * (both.bottom - both.top) >= _NEARLY_ALL * (box.right - box.left) * (box.bottom - box.top)


def _without_an_area(board: Any, box: Box, layers: Sequence[int], net: Any) -> Tuple[List[int], List[int]]:
    """Split *layers* into those where *net* still needs an area as large as *box*, and those where it has one."""
    there = {
        layer: zone for zone, other in _areas(board, layers) for layer in zone.layers
        if zone.net and zone.net.name == net.name and _is_most_of(box, other)
    }
    left = [layer for layer in layers if layer not in there]
    if not left:
        zone = next(iter(there.values()))
        raise EditError(
            f"{net.name} has a copper area there already, on {', '.join(board.get_layer_name(layer) for layer in layers)} "
            f"(id {zone.id.value}). Remove it first to draw another one."
        )
    return left, [layer for layer in layers if layer in there]


def _free_priority(board: Any, box: Box, layers: Sequence[int]) -> Tuple[int, List[Any]]:
    """Return a priority that puts a new zone above those it lies in and below those it covers.

    With it come the zones that need a higher priority for that.  They keep their order.
    """
    under, inside, areas = [], [], list(_areas(board, layers))
    for zone, other in areas:
        if box.contains(other) and _is_most_of(box, other):
            raise EditError(
                f"The zone {_zone_name(zone)} (id {zone.id.value}) is in the same place, and only one of the two can have the copper. "
                "Give points or another layer, or priority: the higher one gets it."
            )
        if box.contains(other):
            inside.append(zone.priority)
        elif other.overlaps(box):
            under.append(zone.priority)
    priority = max(under, default=-1) + 1
    if not inside or min(inside) > priority:
        return priority, []
    more = priority + 1 - min(inside)
    raised = [zone for zone, other in areas if zone.priority >= min(inside) and (box.contains(other) or not other.overlaps(box))]
    for zone in raised:
        zone.priority += more
    return priority, raised
