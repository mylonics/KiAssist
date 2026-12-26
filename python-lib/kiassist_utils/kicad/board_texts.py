"""Writes texts on a board, such as its name and version on the silkscreen, where there is room for them."""

from __future__ import annotations

from typing import Any, List, Optional

from ..kicad_parser.pcb import PCBBoard
from .board_space import _inside, _lines, _place
from .geometry import MM, Box, item_box, mm, text_offsets
from .session import KiCadError
from .symbol_items import EditError

__all__ = ["add_text"]

#: As KiCad's own dialog starts, and the width of its lines as a part of the height.
_SIZE_MM, _LINE = 1.0, 0.15
#: Between the text and everything else, and between two places that are tried.
_GAP, _STEP = round(0.3 * MM), round(0.5 * MM)
_SIDES = {"front": "F", "back": "B"}
#: What people call the layer that is printed on.
_PRINT = ("", "silkscreen", "silks", "silk")


def add_text(
    board: Any, read: PCBBoard, text: str, x: Optional[float] = None, y: Optional[float] = None, near: str = "",
    layer: str = "", side: str = "", size: Optional[float] = None, rotation: float = 0,
) -> str:
    """Write *text* with its middle at *x* and *y*, or at a free place, and return a sentence.

    Args:
        read: The same board as it was read, to know what is where.
        near: A part, a pad or a point to stay close to.  Without it a free place starts at the lower left.
    """
    from kipy.board_types import BoardText
    from kipy.geometry import Vector2

    text = str(text).strip()
    if not text:
        raise EditError("text is empty.")
    if side and side not in _SIDES:
        raise EditError("side must be front or back.")
    size = _SIZE_MM if size is None else size
    if isinstance(size, bool) or not isinstance(size, (int, float)) or not 0.3 <= size <= 50:
        raise EditError(f"size is the height of the letters in mm, {_SIZE_MM:g} by default.")
    target, name = _layer(board, layer, side)
    on_back = name.startswith("B.")

    item = BoardText()
    item.value, item.layer = text, target
    attributes = item.attributes
    attributes.size, attributes.stroke_width = Vector2.from_xy(round(size * MM), round(size * MM)), round(size * _LINE * MM)
    attributes.horizontal_alignment, attributes.vertical_alignment = 2, 2  # both in the middle
    attributes.angle, attributes.mirrored = rotation, on_back
    item.attributes = attributes
    if x is not None and y is not None:
        place = round(x * MM), round(y * MM)
    elif x is not None or y is not None:
        raise EditError("Give x and y, near a part, or neither for a free place.")
    elif not name.endswith("SilkS"):
        raise EditError(f"Free places are only known for the silkscreen. Give x and y for a text on {name}.")
    else:
        place = _free_place(board, read, target, "B" if on_back else "F", text_offsets(item, text, 1.2), near)
    item.position = Vector2.from_xy(*place)
    board.create_items(item)
    said = " ".join(text.split())
    beside = f", close to {near}" if near and x is None else ""
    return f"Write \u201c{said if len(said) <= 60 else said[:59] + chr(0x2026)}\u201d on {board.get_layer_name(target)} at {mm(place[0]):g}, {mm(place[1]):g}{beside}"


def _layer(board: Any, wanted: str, side: str) -> Any:
    """Return the number and KiCad's own name of a layer."""
    from kipy.util.board_layer import canonical_name

    if wanted.strip().lower() in _PRINT:
        wanted = f"{_SIDES[side or 'front']}.SilkS"
    # KiCad shows F.SilkS as F.Silkscreen.
    plain = wanted.strip().lower().replace(".silkscreen", ".silks")
    layers = {name.lower(): (layer, name) for layer in board.get_enabled_layers() if (name := canonical_name(layer)) != "Edge.Cuts"}
    if plain not in layers:
        # Only a name that the user gave a layer has to be asked for, one by one.
        layers = {board.get_layer_name(layer).lower(): (layer, name) for layer, name in layers.values()}
        plain = wanted.strip().lower()
    if plain in layers:
        return layers[plain]
    raise EditError(f"There is no layer {wanted!r} for texts. Use F.Silkscreen, B.Silkscreen, F.Fab, or another layer of the board.")


def _free_place(board: Any, read: PCBBoard, layer: Any, side: str, area: Box, near: str) -> Any:
    outline = _lines(read.outline)
    if not outline:
        raise EditError("The board has no outline yet, so it is not known where a text can go. Give x and y.")
    edge = Box.around((round(px * MM), round(py * MM)) for line in outline for px, py in line).grown(-_GAP)
    try:
        around = _place(read, near) if near else None
    except KiCadError as exc:
        raise EditError(str(exc)) from None
    if around and around.lines:
        aim = Box.around((round(px * MM), round(py * MM)) for line in around.lines for px, py in line)
    else:
        aim = Box(edge.left, edge.bottom, edge.left, edge.bottom)

    def away(box: Box) -> float:
        across, down = max(aim.left - box.right, box.left - aim.right, 0), max(aim.top - box.bottom, box.top - aim.bottom, 0)
        middle = abs(box.left + box.right - aim.left - aim.right) + abs(box.top + box.bottom - aim.top - aim.bottom)
        return (across ** 2 + down ** 2) ** 0.5 + middle / 100

    width, height = area.right - area.left, area.bottom - area.top
    places = [
        Box(left, top, left + width, top + height)
        for left in range(edge.left, edge.right - width + 1, _STEP) for top in range(edge.bottom - height, edge.top - 1, -_STEP)
    ]
    places.sort(key=away)
    taken = [box.grown(_GAP) for box in _taken(board, read, layer, side)]
    vias = [Box.around([(round(via.position.x * MM), round(via.position.y * MM))]).grown(round(via.size / 2 * MM)) for via in read.vias]
    # Print over a via can be read badly, but a board full of them has no other place.
    for avoided in ([*taken, *vias], taken) if vias else (taken,):
        for box in places:
            corners = ((box.left, box.top), (box.right, box.top), (box.right, box.bottom), (box.left, box.bottom))
            if not any(box.overlaps(other) for other in avoided) and all(_inside((px / MM, py / MM), outline) for px, py in corners):
                return box.left - area.left, box.top - area.top
    raise EditError(
        f"There is no free place of {width / MM:.1f} x {height / MM:.1f} mm for this text on that side. "
        "Use a smaller size, break it into lines, or give x and y."
    )


def _taken(board: Any, read: PCBBoard, layer: Any, side: str) -> List[Box]:
    """Return where the parts, pads and other printed things of one side are."""
    def around(points: Any) -> Box:
        return Box.around((round(px * MM), round(py * MM)) for px, py in points)

    boxes = [
        around((point.x, point.y) for point in pad.corners())
        for part in read.footprints for pad in part.pads if part.side == side or "thru_hole" in pad.type
    ]
    boxes += [around(path) for part in read.footprints for path in part.courtyard.get(side, ()) if path]
    for part in board.get_footprints():
        for field in (part.reference_field, part.value_field):
            if field.visible and field.text.value and field.text.layer == layer:
                boxes.append(_written(field.text))
        boxes += [box for shape in part.definition.shapes if shape.layer == layer and (box := item_box(shape))]
    boxes += [box for shape in board.get_shapes() if shape.layer == layer and (box := item_box(shape))]
    boxes += [_written(text) for text in board.get_text() if getattr(text, "layer", None) == layer and hasattr(text, "attributes") and text.value]
    return boxes


def _written(text: Any) -> Box:
    return text_offsets(text, text.value, 1.2).moved(text.position.x, text.position.y)
