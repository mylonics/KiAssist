"""Where things are on a sheet.  All lengths are nanometres, y points down."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, List, Optional, Sequence, Set, Tuple

Point = Tuple[int, int]

MM = 1_000_000
#: KiCad's standard connection grid, 50 mil.
GRID = 1_270_000


def mm(value: int) -> float:
    return round(value / MM, 4)


def snap(value: float) -> int:
    return round(value / GRID) * GRID


@dataclass(frozen=True)
class Box:
    left: int
    top: int
    right: int
    bottom: int

    @staticmethod
    def around(points: Iterable[Point]) -> "Box":
        xs, ys = zip(*points)
        return Box(min(xs), min(ys), max(xs), max(ys))

    def grown(self, by: int) -> "Box":
        return Box(self.left - by, self.top - by, self.right + by, self.bottom + by)

    def moved(self, dx: int, dy: int) -> "Box":
        return Box(self.left + dx, self.top + dy, self.right + dx, self.bottom + dy)

    def joined(self, other: Optional["Box"]) -> "Box":
        if other is None:
            return self
        return Box(
            min(self.left, other.left), min(self.top, other.top),
            max(self.right, other.right), max(self.bottom, other.bottom),
        )

    def common(self, other: "Box") -> "Box":
        """Return the area that is in both; only for boxes that overlap."""
        return Box(
            max(self.left, other.left), max(self.top, other.top),
            min(self.right, other.right), min(self.bottom, other.bottom),
        )

    def overlaps(self, other: "Box") -> bool:
        return (
            self.left < other.right and other.left < self.right
            and self.top < other.bottom and other.top < self.bottom
        )

    def contains(self, other: "Box") -> bool:
        return (
            self.left <= other.left and self.top <= other.top
            and self.right >= other.right and self.bottom >= other.bottom
        )


#: Width and height by the number of kiapi's PageSize.
_PAGE_SIZES_MM = {
    1: (210, 148), 2: (297, 210), 3: (420, 297), 4: (594, 420), 5: (841, 594), 6: (1189, 841),
    7: (279.4, 215.9), 8: (431.8, 279.4), 9: (558.8, 431.8), 10: (863.6, 558.8), 11: (1117.6, 863.6),
    12: (812.8, 812.8), 13: (279.4, 215.9), 14: (355.6, 215.9), 15: (431.8, 279.4),
}


def page_frame(view: Any, margin: int = 10 * MM) -> Optional[Box]:
    """Return the area inside the frame that KiCad draws on a page, or ``None``."""
    page = view.get_page_settings().proto
    width, height = _PAGE_SIZES_MM.get(page.page_size, (0, 0))
    if page.HasField("user_page_size") and page.user_page_size.x_nm:
        width, height = page.user_page_size.x_nm / MM, page.user_page_size.y_nm / MM
    elif page.orientation == 2:  # portrait
        width, height = height, width
    return Box(0, 0, int(width * MM), int(height * MM)).grown(-margin) if width else None


def turned(point: Point, quarter_turns: int, mirror_x: bool = False, mirror_y: bool = False) -> Point:
    """Turn *point* counterclockwise around the origin, then mirror it.

    This is the order KiCad uses for symbols.
    """
    x, y = point
    for _ in range(quarter_turns % 4):
        x, y = y, -x
    return (-x if mirror_y else x), (-y if mirror_x else y)


@dataclass(frozen=True)
class Pin:
    """The connection point of a pin on a sheet."""

    number: str
    name: str
    position: Point
    #: Unit step away from the symbol, for example ``(-1, 0)`` on its left side.
    outward: Point
    id: str
    active: bool = True  #: belongs to the unit that is placed


# From kiapi SchematicPinOrientation: the way the pin runs to the symbol.
_INWARD = {1: (1, 0), 2: (-1, 0), 3: (0, -1), 4: (0, 1)}


def _transform(symbol: Any) -> Tuple[int, bool, bool]:
    transform = symbol.transform
    # SSO_0 is 1, SSO_90 is 2 and so on; 0 means unknown.
    return max(transform.orientation - 1, 0), transform.mirror_x, transform.mirror_y


def _unit_of(symbol: Any) -> int:
    return getattr(symbol, "unit", 1) or 1


def _children(definition: Any, unit: int) -> Iterable[Any]:
    for child in definition.items:
        if not child.unit or child.unit == unit:
            yield child.item


def _own_pins(definition: Any, unit: int) -> Set[str]:
    """Return the ids of the pins of one unit."""
    return {item.id.value for item in _children(definition, unit) if type(item).__name__ == "SchematicPin"}


def definition_pins(definition: Any, unit: int = 0) -> List[Pin]:
    """Return the pins of a library symbol, around its origin.

    With *unit*, only those of that unit.
    """
    own = _own_pins(definition, unit) if unit else None
    return [
        Pin(
            pin.number, pin.name, (pin.position.x, pin.position.y),
            tuple(-step for step in _INWARD.get(pin.orientation, (0, 0))), pin.id.value,
        )
        for pin in definition.pins if own is None or pin.id.value in own
    ]


def symbol_pins(symbol: Any) -> List[Pin]:
    """Return the pins of a placed symbol where they are on the sheet."""
    turns = _transform(symbol)
    unit = _unit_of(symbol)
    own = _own_pins(symbol.definition, unit)
    pins = []
    for pin in symbol.definition.pins:
        x, y = turned((pin.position.x, pin.position.y), *turns)
        dx, dy = turned(_INWARD.get(pin.orientation, (0, 0)), *turns)
        pins.append(Pin(
            pin.number, pin.active_alternate or pin.name,
            (symbol.position.x + x, symbol.position.y + y), (-dx, -dy),
            pin.id.value, pin.id.value in own,
        ))
    return pins


def _shape_points(shape: Any) -> List[Point]:
    """Return points whose convex outline is about the area of a drawn shape."""
    if type(shape).__name__ == "Polygon":
        return [
            (node.point.x, node.point.y) if node.has_point else (node.arc.mid.x, node.arc.mid.y)
            for polygon in shape.polygons for node in polygon.outline.nodes
        ]
    if type(shape).__name__ == "Segment":
        return [(shape.start.x, shape.start.y), (shape.end.x, shape.end.y)]
    try:
        box = shape.bounding_box()
    except (AttributeError, ValueError, NotImplementedError):
        return []
    x, y, width, height = box.pos.x, box.pos.y, box.size.x, box.size.y
    if type(shape).__name__ == "Circle":
        # An octagon: the corners of the box are outside a circle.
        near, far = round(width * 0.146), round(width * 0.854)
        return [
            (x + near, y), (x + far, y), (x + width, y + near), (x + width, y + far),
            (x + far, y + height), (x + near, y + height), (x, y + far), (x, y + near),
        ]
    return [(x, y), (x + width, y), (x + width, y + height), (x, y + height)]


def body_points(definition: Any, unit: int = 1) -> List[Point]:
    """Return points around what a symbol draws, without its pins and texts."""
    return [
        point for item in _children(definition, unit)
        if type(item).__name__ != "SchematicPin" and getattr(item, "shape", None) is not None
        for point in _shape_points(item.shape)
    ]


def body_box(definition: Any, unit: int = 1) -> Box:
    """Return the area of a symbol around its origin, without its pins and texts.

    A unit with only supply pins draws nothing.  There it is the space between
    the pins, where their names are.
    """
    points = body_points(definition, unit)
    if not points:
        for item in _children(definition, unit):
            if type(item).__name__ == "SchematicPin":
                dx, dy = _INWARD.get(item.orientation, (0, 0))
                x, y = item.position.x + dx * item.length, item.position.y + dy * item.length
                points += [(x - dy * GRID, y - dx * GRID), (x + dy * GRID, y + dx * GRID)]
    return Box.around(points or [(0, 0)])


def drawing_box(definition: Any, unit: int = 1) -> Box:
    """Return the area a symbol covers around its origin, without its texts."""
    points: List[Point] = [(0, 0), *body_points(definition, unit)]
    for item in _children(definition, unit):
        if type(item).__name__ == "SchematicPin":
            x, y = item.position.x, item.position.y
            dx, dy = _INWARD.get(item.orientation, (0, 0))
            points += [(x, y), (x + dx * item.length, y + dy * item.length)]
    return Box.around(points)


def _on_sheet(symbol: Any, points: Iterable[Point]) -> List[Point]:
    turns = _transform(symbol)
    x, y = symbol.position.x, symbol.position.y
    return [(x + dx, y + dy) for dx, dy in (turned(point, *turns) for point in points)]


def symbol_box(symbol: Any) -> Box:
    """Return the area a placed symbol covers, without its texts."""
    box = drawing_box(symbol.definition, _unit_of(symbol))
    return Box.around(_on_sheet(symbol, ((box.left, box.top), (box.right, box.bottom))))


def symbol_outline(symbol: Any) -> List[Point]:
    """Return the convex outline of the body of a placed symbol, without pins."""
    return outline(_on_sheet(symbol, body_points(symbol.definition, _unit_of(symbol))))


# ------------------------------------------------------------------- texts

#: The room characters take in KiCad's own font, as a part of the text size.
_WIDTHS = {
    character: width for width, characters in (
        (0.38, "`"), (0.48, "!',.:;Iij"), (0.52, "l"), (0.57, "^ft"), (0.62, "r"), (0.67, "()[\\]{}"),
        (0.76, ' "*JT_vy°~'), (0.81, "Lksxz"), (0.86, "?AFVYce"), (0.91, "Eabdghnopqu"), (1.0, "#BCDGKPR"),
        (1.05, "/HNOQUwµ"), (1.14, "%MWΩ"), (1.24, "&+-<=>±"), (1.33, "m@"),
    ) for character in characters
}
_LEFT, _CENTER, _RIGHT = 1, 2, 3  # kiapi's HorizontalAlignment
_TOP, _BOTTOM = 1, 3  # kiapi's VerticalAlignment


def text_width(text: str, size: int = GRID) -> int:
    """Return the length of one line of text in KiCad's own font."""
    plain = re.sub(r"[~^_]\{([^}]*)\}", r"\1", text)
    return int((sum(_WIDTHS.get(character, 0.95) for character in plain) + 0.17) * size)


def text_offsets(text: Any, shown: str, height: float) -> Box:
    """Return the area of *shown* around the point where *text* is anchored."""
    attributes = text.attributes
    size = getattr(attributes.size, "x", 0) or GRID
    lines = shown.split("\n")
    width = max(text_width(line, size) for line in lines)
    half = int((len(lines) - 1) * size * 0.8 + size * height / 2)
    left = {_LEFT: 0, _RIGHT: -width}.get(attributes.horizontal_alignment, -width // 2)
    top = {_TOP: 0, _BOTTOM: -2 * half}.get(attributes.vertical_alignment, -half)
    corners = ((left, top), (left + width, top + 2 * half))
    return Box.around(turned(corner, round(attributes.angle / 90)) for corner in corners)


def text_box(text: Any, *, height: float = 1.6) -> Optional[Box]:
    """Return the area of a text on a sheet.

    *height* is the height of a line as a part of the text size: 1.6 with the
    space KiCad keeps around it, about 1.2 for the letters themselves.
    """
    if not text.value:
        return None
    return text_offsets(text, text.value, height).moved(text.position.x, text.position.y)


def field_box(symbol: Any, field: Any, *, height: float = 1.6) -> Optional[Box]:
    """Return the area of a field of a placed symbol, or ``None`` when it is not shown."""
    if not field.visible or not field.text.value:
        return None
    shown = f"{field.name}: {field.text.value}" if field.show_name else field.text.value
    offsets = text_offsets(field.text, shown, height)
    # KiCad turns the text of a field along with its symbol.
    corners = [turned(p, *_transform(symbol)) for p in ((offsets.left, offsets.top), (offsets.right, offsets.bottom))]
    return Box.around(corners).moved(field.text.position.x, field.text.position.y)


def shown_fields(symbol: Any) -> List[Any]:
    """Return the fields of a symbol that can be seen on the sheet."""
    fields = (
        symbol.reference_field, symbol.value_field, symbol.footprint_field, symbol.datasheet_field,
        symbol.description_field, *symbol.user_fields,
    )
    return [field for field in fields if field.visible and field.text.value]


def label_box(kind: str, text: str, position: Point, spin: int, size: int = GRID) -> Box:
    """Return the area of a ``"local"``, ``"global"`` or ``"hierarchical"`` label.

    *spin* is the way it runs: 1 left, 2 up, 3 right, 4 down, as in kiapi's
    SchematicLabelSpinStyle.
    """
    width = text_width(text, size)
    if kind == "local":  # above the wire it names
        area = Box(0, -int(size * 1.25), width, -int(size * 0.1))
    else:
        half = int(size * 0.88) if kind == "global" else int(size * 0.6)
        area = Box(0, -half, width + int(size * 1.6), half)
    if spin in (1, 3):
        placed = area if spin == 3 else Box(-area.right, area.top, 0, area.bottom)
    else:  # read from below, so that the text is left of an upright wire
        placed = Box(area.top, -area.right, area.bottom, 0) if spin == 2 else Box(area.top, 0, area.bottom, area.right)
    return placed.moved(*position)


# ---------------------------------------------------------------- outlines


def outline(points: Iterable[Point]) -> List[Point]:
    """Return the convex outline around *points*."""
    ordered = sorted(set(points))
    if len(ordered) < 3:
        return ordered

    def half(sequence: Iterable[Point]) -> List[Point]:
        kept: List[Point] = []
        for x, y in sequence:
            while len(kept) > 1:
                (x1, y1), (x2, y2) = kept[-2:]
                if (x2 - x1) * (y - y1) - (y2 - y1) * (x - x1) > 0:
                    break
                kept.pop()
            kept.append((x, y))
        return kept[:-1]

    return half(ordered) + half(reversed(ordered))


def overlap_depth(a: Sequence[Point], b: Sequence[Point]) -> float:
    """Return how far two convex outlines reach into each other, 0 when apart.

    That is how far one of them has to move to be clear of the other.  A line
    is an outline with two points.
    """
    least = float("inf")
    for shape in (a, b):
        for (x1, y1), (x2, y2) in zip(shape, [*shape[1:], shape[0]]):
            across = (y2 - y1, x1 - x2)
            length = (across[0] ** 2 + across[1] ** 2) ** 0.5
            if not length:
                continue
            spans = [[(x * across[0] + y * across[1]) / length for x, y in points] for points in (a, b)]
            least = min(least, max(spans[0]) - min(spans[1]), max(spans[1]) - min(spans[0]))
            if least <= 0:
                return 0.0
    return least if least != float("inf") else 0.0


def item_box(item: Any) -> Optional[Box]:
    """Return the area an item of a sheet or board covers, or ``None``."""
    kind = type(item).__name__
    if kind == "SchematicSymbolInstance":
        box = symbol_box(item)
        for field in shown_fields(item):
            box = box.joined(field_box(item, field))
        return box
    if kind in ("SchematicLine", "Track", "ArcTrack"):
        return Box.around([(item.start.x, item.start.y), (item.end.x, item.end.y)])
    if kind == "SheetSymbol":
        x, y = item.position.x, item.position.y
        return Box(x, y, x + item.size.x, y + item.size.y)
    if kind.endswith("Label"):
        position = item.position.x, item.position.y
        shape = {"LocalLabel": "local", "HierarchicalLabel": "hierarchical"}.get(kind, "global")
        size = getattr(item.text.attributes.size, "x", 0) or GRID
        area = label_box(shape, item.text.value, position, item.spin_style, size)
        return area.joined(Box.around([position]).grown(GRID // 4))
    if kind == "SchematicText":
        return text_box(item.text)
    if kind == "FootprintInstance":
        points = []
        for pad in item.definition.pads:
            half = max(pad.padstack.copper_layers[0].size.x, pad.padstack.copper_layers[0].size.y) // 2 if pad.padstack.copper_layers else 0
            points += [(pad.position.x - half, pad.position.y - half), (pad.position.x + half, pad.position.y + half)]
        return Box.around(points or [(item.position.x, item.position.y)])
    if hasattr(item, "bounding_box"):
        try:
            box = item.bounding_box()
            return Box(box.pos.x, box.pos.y, box.pos.x + box.size.x, box.pos.y + box.size.y)
        except (AttributeError, ValueError, NotImplementedError):
            return None
    if hasattr(item, "position"):
        x, y = item.position.x, item.position.y
        return Box(x, y, x, y).grown(GRID // 2)
    return None
