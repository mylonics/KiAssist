"""Where things are on a sheet.  All lengths are nanometres, y points down."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, List, Optional, Tuple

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


def symbol_pins(symbol: Any) -> List[Pin]:
    """Return the pins of a placed symbol where they are on the sheet."""
    turns = _transform(symbol)
    unit = _unit_of(symbol)
    own = {item.id.value for item in _children(symbol.definition, unit) if type(item).__name__ == "SchematicPin"}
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


def drawing_box(definition: Any, unit: int = 1) -> Box:
    """Return the area a symbol covers around its origin, without its texts."""
    points: List[Point] = [(0, 0)]
    for item in _children(definition, unit):
        if type(item).__name__ == "SchematicPin":
            x, y = item.position.x, item.position.y
            dx, dy = _INWARD.get(item.orientation, (0, 0))
            points += [(x, y), (x + dx * item.length, y + dy * item.length)]
        elif getattr(item, "shape", None) is not None:
            try:
                box = item.shape.bounding_box()
            except (AttributeError, ValueError, NotImplementedError):
                continue
            points += [(box.pos.x, box.pos.y), (box.pos.x + box.size.x, box.pos.y + box.size.y)]
    return Box.around(points)


def symbol_box(symbol: Any) -> Box:
    """Return the area a placed symbol covers, without its texts."""
    box = drawing_box(symbol.definition, _unit_of(symbol))
    turns = _transform(symbol)
    corners = [turned(p, *turns) for p in ((box.left, box.top), (box.right, box.bottom))]
    return Box.around(corners).moved(symbol.position.x, symbol.position.y)


def _text_box(text: Any) -> Optional[Box]:
    """Return roughly the area of a text."""
    if not text.value:
        return None
    size = getattr(text.attributes.size, "x", 0) or GRID
    lines = text.value.split("\n")
    half_width = int(max(map(len, lines)) * size * 0.5)
    half_height = int(len(lines) * size * 0.8)
    x, y = text.position.x, text.position.y
    if round(text.attributes.angle) % 180:
        half_width, half_height = half_height, half_width
    return Box(x - half_width, y - half_height, x + half_width, y + half_height)


def item_box(item: Any) -> Optional[Box]:
    """Return the area an item of a sheet or board covers, or ``None``."""
    kind = type(item).__name__
    if kind == "SchematicSymbolInstance":
        box = symbol_box(item)
        for field in (item.reference_field, item.value_field, *item.user_fields):
            if field.visible and (text := _text_box(field.text)):
                box = box.joined(text)
        return box
    if kind in ("SchematicLine", "Track", "ArcTrack"):
        return Box.around([(item.start.x, item.start.y), (item.end.x, item.end.y)])
    if kind == "SheetSymbol":
        x, y = item.position.x, item.position.y
        return Box(x, y, x + item.size.x, y + item.size.y)
    if kind.endswith("Label"):
        x, y = item.position.x, item.position.y
        # Left, up, right, down in kiapi's SchematicLabelSpinStyle.
        dx, dy = {1: (-1, 0), 2: (0, -1), 3: (1, 0), 4: (0, 1)}.get(item.spin_style, (1, 0))
        length = int((len(item.text.value) + 1.5) * GRID)
        half = GRID * 2 // 3
        return Box.around([(x, y), (x + dx * length, y + dy * length)]).joined(Box(x - half, y - half, x + half, y + half))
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
