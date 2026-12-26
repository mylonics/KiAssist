"""Puts the references of parts where they can be read on the finished board.

After parts were moved, R3 is printed over a pad of U2 and C4 over C5.  KiCad
says so for each of them, but moving thirty texts one by one is work that nobody
likes.  Here each goes to a free place at its part: above, below or beside it.
"""

from __future__ import annotations

import math
from typing import Any, Collection, Dict, Iterable, Iterator, List, NamedTuple, Optional, Tuple

from ..kicad_parser.pcb import PCBBoard, PCBFootprint
from .geometry import MM, item_box, text_offsets, text_width

__all__ = ["place_references"]

_Box = Tuple[float, float, float, float]  #: left, top, right, bottom, in mm

#: Between a text and the room that its part needs, and between it and everything else.
_GAP_MM, _FREE_MM = 0.15, 0.12
#: What it costs to be on top of something.  A part covers a text, but a pad or another text ruins it.
_ON_PAD, _ON_TEXT, _ON_LINE, _ON_PART, _OFF_BOARD = 30.0, 20.0, 10.0, 8.0, 40.0
_STEP_MM = 0.5
#: Up to this size a drawing on the board is kept free as a whole.
_SMALL_MM = 10.0
_ROUNDS = 3


class _Place(NamedTuple):
    cost: float
    x: float
    y: float
    upright: bool
    box: _Box


def place_references(
    document: Any, board: PCBBoard, ids: Optional[Collection[str]] = None, along_parts: bool = False, only_covered: bool = False,
) -> Tuple[List[str], List[str]]:
    """Move the visible references of the parts *ids*, or of all parts.

    Args:
        document:    The board that is open in KiCad.
        board:       The same as it was read, with every part where it is now.
        along_parts: Only as each part lies.  KiCad 11.0 knows no other angle for a text in a board that is open.
        only_covered: Leave those that can be read where they are.

    Returns:
        The references that were moved, and those that still lie on top of something.
    """
    from kipy.geometry import Vector2
    from kipy.proto.board.board_types_pb2 import BoardLayer

    layers = {BoardLayer.BL_F_SilkS: "F", BoardLayer.BL_B_SilkS: "B"}
    parts = {part.uuid: part for part in board.footprints}
    pads = {side: [_around(pad.corners()[:4]) for part in board.footprints for pad in part.pads
                   if part.side == side or "thru_hole" in pad.type] for side in "FB"}
    bodies = {side: {part.uuid: _around(point for path in part.courtyard[side] for point in path)
                     for part in board.footprints if part.courtyard.get(side)} for side in "FB"}
    edge = _around((point.x, point.y) for point in board.edge) if board.edge else None
    #: What the parts have printed around them.
    drawn: Dict[str, List[_Box]] = {"F": [], "B": []}
    moving: List[Tuple[Any, PCBFootprint, str]] = []
    #: The texts that stay, and later also the ones that were placed.
    texts: Dict[str, Dict[str, _Box]] = {"F": {}, "B": {}}
    for footprint in document.get_footprints():
        part = parts.get(footprint.id.value)
        for field in (footprint.reference_field, footprint.value_field):
            side = layers.get(field.text.layer, "")
            if part is None or not side or not field.visible or not field.text.value:
                continue
            box = _box_of(field.text)
            if field.name == "Reference" and part.uuid in bodies[side] and (
                ids is None or part.uuid in ids or any(_touch(box, bodies[side][one]) for one in ids if one in bodies[side])
            ):
                moving.append((footprint, part, side))
            else:
                texts[side][f"{part.uuid} {field.name}"] = box
        for shape in footprint.definition.shapes:
            if only_covered and (side := layers.get(shape.layer, "")):
                drawn[side] += _drawn_line(shape)  # what is inside of a frame can be read
            elif (side := layers.get(shape.layer, "")) and (area := item_box(shape)):
                drawn[side].append((area.left / MM, area.top / MM, area.right / MM, area.bottom / MM))
        for text in footprint.definition.texts:
            if (side := layers.get(getattr(text, "layer", None), "")) and type(text).__name__ == "BoardText" and text.value:
                texts[side][text.id.value] = _box_of(text)
    for shape in document.get_shapes():
        if side := layers.get(shape.layer, ""):
            drawn[side] += _drawn_line(shape)
    for text in document.get_text():
        if side := layers.get(getattr(text, "layer", None), ""):
            if hasattr(text, "attributes") and text.value:
                texts[side][text.id.value] = _box_of(text)

    if only_covered:
        now = {part.uuid: (side, _box_of(footprint.reference_field.text)) for footprint, part, side in moving}
        for entry in list(moving):
            uuid, side = entry[1].uuid, entry[2]
            box = now[uuid][1]
            over = [
                *pads[side], *drawn[side], *texts[side].values(),
                *(other for one, (where, other) in now.items() if one != uuid and where == side),
                *(bodies[side][one] for one in ids or () if one != uuid and one in bodies[side]),
            ]
            if not any(_touch(box, one) for one in over):
                moving.remove(entry)
                texts[side][uuid] = box

    # Small parts have less room around them that is theirs.
    moving.sort(key=lambda entry: _size(bodies[entry[2]][entry[1].uuid]))
    chosen: Dict[str, _Place] = {}
    choices: Dict[str, List[_Place]] = {}
    for footprint, part, side in moving:
        body = bodies[side][part.uuid]
        around = _grown(body, 12.0)
        near_pads, lines = ([box for box in some[side] if _touch(box, around)] for some in (pads, drawn))
        near_bodies = [box for uuid, box in bodies[side].items() if uuid != part.uuid and _touch(box, around)]
        text = footprint.reference_field.text
        size = text.attributes.size
        width, height = text_width(text.value, size.x or MM) / MM, (size.y or MM) / MM * 1.15
        found = []
        lies = footprint.orientation.degrees % 180
        for cost, x, y, upright in _around_part(body, width, height):
            if along_parts and upright != (45 < lies < 135):
                continue
            w, h = (height, width) if upright else (width, height)
            box = x - w / 2, y - h / 2, x + w / 2, y + h / 2
            free = _grown(box, _FREE_MM)
            cost += _ON_PAD * sum(_touch(free, pad) for pad in near_pads) + _ON_PART * sum(_touch(box, one) for one in near_bodies)
            cost += _ON_LINE * any(_touch(free, line) for line in lines)
            if edge and not (edge[0] <= free[0] and edge[1] <= free[1] and free[2] <= edge[2] and free[3] <= edge[3]):
                cost += _OFF_BOARD
            found.append(_Place(cost, x, y, upright, box))
        choices[part.uuid] = sorted(found)
    for _ in range(_ROUNDS):
        changed = False
        for _, part, side in moving:
            others = [box for uuid, box in texts[side].items() if uuid != part.uuid]
            best = _best(choices[part.uuid], others)
            changed |= best != chosen.get(part.uuid)
            chosen[part.uuid] = best
            texts[side][part.uuid] = best.box
        if not changed:
            break

    covered = []
    for footprint, part, _ in moving:
        place, field = chosen[part.uuid], footprint.reference_field
        text = field.text
        text.position = Vector2.from_xy(round(place.x * MM), round(place.y * MM))
        attributes = text.attributes
        attributes.angle = footprint.orientation.degrees if along_parts else 90.0 if place.upright else 0.0
        attributes.horizontal_alignment, attributes.vertical_alignment = 2, 2  # both in the middle
        text.attributes = attributes
        field.text = text
        footprint.reference_field = field
        if place.cost >= _ON_PART:
            covered.append(part.reference)
    if moving:
        document.update_items([footprint for footprint, _, _ in moving])
    return [part.reference for _, part, _ in moving], covered


def _best(places: List[_Place], texts: Iterable[_Box]) -> _Place:
    """Return the first place that is best, now that *texts* are where they are."""
    texts = list(texts)
    best = None
    for place in places:
        if best and place.cost >= best.cost:
            break  # they are sorted
        free = _grown(place.box, _FREE_MM)
        cost = place.cost + _ON_TEXT * sum(_touch(free, text) for text in texts)
        if best is None or cost < best.cost:
            best = place._replace(cost=cost)
    return best


def _around_part(body: _Box, width: float, height: float) -> Iterator[Tuple[float, float, float, bool]]:
    """Return places for the middle of a text around *body*, with how unusual each is, and if the text is upright."""
    left, top, right, bottom = body
    x, y, wide, high = (left + right) / 2, (top + bottom) / 2, right - left, bottom - top
    for away in (0.0, 0.6, 1.4):
        gap = _GAP_MM + away
        for upright, w, h, unusual in ((False, width, height, 0.0), (True, height, width, 0.3)):
            for along in _steps((wide + w) / 2):
                cost = unusual + 1.5 * away + 0.15 * abs(along)
                yield cost, x + along, top - gap - h / 2, upright
                yield cost + 0.1, x + along, bottom + gap + h / 2, upright
            for along in _steps((high + h) / 2):
                cost = unusual + 0.2 + 1.5 * away + 0.15 * abs(along)
                yield cost, right + gap + w / 2, y + along, upright
                yield cost + 0.05, left - gap - w / 2, y + along, upright
    # On the part itself it can only be read until the part is there.
    yield 4.0, x, y, False
    yield 4.2, x, y, True


def _steps(most: float) -> Iterator[float]:
    yield 0.0
    for number in range(1, int(most / _STEP_MM) + 1):
        yield number * _STEP_MM
        yield -number * _STEP_MM


# --------------------------------------------------------------- geometry


def _drawn_line(shape: Any) -> Iterator[_Box]:
    """Return the areas that a line or frame on the silkscreen covers.  What is inside of a frame is free."""
    from kipy.geometry import Vector2

    kind = type(shape).__name__
    if kind == "BoardSegment":
        lines = [(shape.start, shape.end)]
    elif kind == "BoardRectangle" and not shape.attributes.fill.filled:
        (left, top), (right, bottom) = (shape.top_left.x, shape.top_left.y), (shape.bottom_right.x, shape.bottom_right.y)
        corners = [Vector2.from_xy(*corner) for corner in ((left, top), (right, top), (right, bottom), (left, bottom))]
        lines = list(zip(corners, [*corners[1:], corners[0]]))
    else:
        area = item_box(shape)
        if area and max(area.right - area.left, area.bottom - area.top) <= _SMALL_MM * MM:
            yield area.left / MM, area.top / MM, area.right / MM, area.bottom / MM
        return
    for start, end in lines:
        dx, dy = end.x - start.x, end.y - start.y
        # A slanting line in short pieces, since the box around all of it is mostly empty.
        pieces = 1 if not dx or not dy else max(1, round(math.hypot(dx, dy) / MM))
        points = [((start.x + dx * n / pieces) / MM, (start.y + dy * n / pieces) / MM) for n in range(pieces + 1)]
        yield from (_around(pair) for pair in zip(points, points[1:]))


def _box_of(text: Any) -> _Box:
    box = text_offsets(text, text.value, 1.15)
    x, y = text.position.x, text.position.y
    return (box.left + x) / MM, (box.top + y) / MM, (box.right + x) / MM, (box.bottom + y) / MM


def _around(points: Iterable[Any]) -> _Box:
    xs, ys = zip(*((point.x, point.y) if hasattr(point, "x") else point for point in points))
    return min(xs), min(ys), max(xs), max(ys)


def _grown(box: _Box, by: float) -> _Box:
    return box[0] - by, box[1] - by, box[2] + by, box[3] + by


def _touch(a: _Box, b: _Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _size(box: _Box) -> float:
    return (box[2] - box[0]) * (box[3] - box[1])
