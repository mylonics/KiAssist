"""Makes and changes footprints, from the few numbers that a datasheet gives.

A model says where the rows of pads are and how large the body is.  What every
footprint needs besides, courtyard, silkscreen, outline and the mark at pin 1,
follows from that here, and follows again when the pads change.  Lengths are in
millimetres from the middle of the part, and y points down.  Nothing is written
here.
"""

from __future__ import annotations

import math
import re
from typing import Any, Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from .kicad.session import KiCadError
from .kicad_parser._helpers import _find as find
from .kicad_parser.footprint import NEW_FOOTPRINT_FORMAT, Footprint, FootprintGraphic, Pad
from .kicad_parser.models import Effects, Position, Property
from .kicad_parser.sexpr import QStr, SExpr

__all__ = ["change_footprint", "create_footprint", "described"]

Box = Tuple[float, float, float, float]  #: left, top, right, bottom

TYPES = ("smd", "thru_hole", "np_thru_hole", "connect")
SHAPES = ("roundrect", "rect", "circle", "oval")
_ROW = ("numbers", "x", "y", "pitch_x", "pitch_y", "width", "height", "shape", "drill", "type", "layers")
_CHANGES = (
    "numbers", "x", "y", "move_x", "move_y", "width", "height", "outside", "inside", "shape", "drill", "layers", "new_numbers",
)
#: Around pads and body, as in KiCad's own libraries.
_COURTYARD = 0.25
_SILK, _FAB, _YARD = 0.12, 0.1, 0.05  # widths of lines
#: Between the silkscreen and the copper of a pad.
_SILK_GAP = 0.2
_MOST_PADS = 3000


# ---------------------------------------------------------------- reading


def _number(value: Any, name: str, least: float = -math.inf) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = math.nan
    if not math.isfinite(number) or number < least:
        raise KiCadError(f"{name} must be a number of millimetres{' above 0' if least > 0 else ''}, not {value!r}.")
    return number


def _numbers(text: Any) -> List[str]:
    """Return the pads of ``"1-5"``, ``"10-6"``, ``"A1-A8"`` or ``"1, 3, 11"``."""
    found: List[str] = []
    for word in str(text if text is not None else "").replace("–", "-").split(","):
        word = re.sub(r"\s*-\s*", "-", word.strip())
        span = re.fullmatch(r"([A-Za-z]*)(\d+)-([A-Za-z]*)(\d+)", word)
        if span and span[1] == span[3]:
            first, last = int(span[2]), int(span[4])
            if abs(last - first) >= _MOST_PADS:
                raise KiCadError(f"{word} are too many pads.")
            step = 1 if last >= first else -1
            found += [f"{span[1]}{n}" for n in range(first, last + step, step)]
        elif word:
            found.append(word)
    return found


def _rows(rows: Any, what: str, example: str, allowed: Sequence[str]) -> List[Mapping[str, Any]]:
    if isinstance(rows, (str, Mapping)) or not all(isinstance(row, Mapping) for row in rows):
        raise KiCadError(f"{what} is a list such as [{example}].")
    for row in rows:
        if unknown := sorted(row.keys() - set(allowed)):
            raise KiCadError(f"{what} does not know {', '.join(unknown)}. It knows {', '.join(allowed)}.")
    return [{key: value for key, value in row.items() if value is not None} for row in rows]


_ROW_EXAMPLE = '{"numbers": "1-5", "x": -1.65, "y": -1, "pitch_y": 0.5, "width": 0.8, "height": 0.28}'


def _pads_of(rows: Any, what: str) -> List[Pad]:
    """Return the pads of rows, each from its first pad and the way to the next one."""
    pads: List[Pad] = []
    for row in _rows(rows, what, _ROW_EXAMPLE, _ROW):
        drill = _number(row.get("drill", 0), "drill", 0)
        kind = str(row.get("type") or ("thru_hole" if drill else "smd"))
        if kind not in TYPES:
            raise KiCadError(f"The type of a pad is one of {', '.join(TYPES)}, not {kind!r}.")
        if drill and kind in ("smd", "connect"):
            raise KiCadError(f"Pad {row.get('numbers')} has a drill, so its type is thru_hole or np_thru_hole.")
        if "thru_hole" in kind and not drill:
            raise KiCadError(f"Pad {row.get('numbers')} needs a drill.")
        numbers = _numbers(row.get("numbers")) or ([""] if kind == "np_thru_hole" else [])
        if not numbers or "x" not in row or "y" not in row or "width" not in row:
            raise KiCadError(f"Each row of pads needs numbers, x, y, width and height, such as {_ROW_EXAMPLE}, not {dict(row)!r}.")
        size = _number(row["width"], "width", 1e-3), _number(row.get("height", row["width"]), "height", 1e-3)
        step = _number(row.get("pitch_x", 0), "pitch_x"), _number(row.get("pitch_y", 0), "pitch_y")
        if len(numbers) > 1 and step == (0, 0):
            raise KiCadError(f"Pads {row['numbers']} need pitch_x or pitch_y, the way from each to the next.")
        x, y = _number(row["x"], "x"), _number(row["y"], "y")
        for place, number in enumerate(numbers):
            shape = str(row.get("shape") or _usual_shape(kind, number, size))
            pads.append(_pad(number, kind, shape, (x + place * step[0], y + place * step[1]), size, drill, row.get("layers")))
    if len(pads) > _MOST_PADS:
        raise KiCadError(f"{len(pads)} pads are too many.")
    return pads


def _usual_shape(kind: str, number: str, size: Tuple[float, float]) -> str:
    if kind == "smd" or kind == "connect":
        return "roundrect"
    if number in ("1", "A1"):
        return "rect"  # shows pin 1 on both sides
    return "circle" if size[0] == size[1] else "oval"


def _pad(
    number: str, kind: str, shape: str, at: Tuple[float, float], size: Tuple[float, float], drill: float, layers: Any,
) -> Pad:
    if shape not in SHAPES:
        raise KiCadError(f"The shape of a pad is one of {', '.join(SHAPES)}, not {shape!r}.")
    if isinstance(layers, str) or not layers:
        layers = [layers] if layers else ["*.Cu", "*.Mask"] if "thru_hole" in kind else ["F.Cu", "F.Paste", "F.Mask"]
    tree: List[SExpr] = [
        "pad", QStr(number), kind, shape, ["at", round(at[0], 4) + 0.0, round(at[1], 4) + 0.0], ["size", *size],
        *([["drill", drill]] if drill else []), ["layers", *(QStr(str(layer)) for layer in layers)],
    ]
    if shape == "roundrect":
        tree.append(["roundrect_rratio", _ratio(size)])
    return Pad.from_tree(tree)


def _ratio(size: Tuple[float, float]) -> float:
    """Return how round the corners are: a quarter of the short side, but not more than 0.25 mm."""
    return round(min(0.25, 0.25 / min(size)), 4)


# --------------------------------------------------------------- geometry


def _box(pad: Pad) -> Box:
    angle = math.radians(pad.position.angle)
    cos, sin = abs(math.cos(angle)), abs(math.sin(angle))
    across, down = (pad.size[0] * cos + pad.size[1] * sin) / 2, (pad.size[0] * sin + pad.size[1] * cos) / 2
    return pad.position.x - across, pad.position.y - down, pad.position.x + across, pad.position.y + down


def _around(boxes: Iterable[Box]) -> Optional[Box]:
    boxes = list(boxes)
    if not boxes:
        return None
    lefts, tops, rights, bottoms = zip(*boxes)
    return min(lefts), min(tops), max(rights), max(bottoms)


def _wider(box: Box, by: float) -> Box:
    return box[0] - by, box[1] - by, box[2] + by, box[3] + by


def _touch(a: Box, b: Box) -> bool:
    return a[0] < b[2] - 1e-6 and b[0] < a[2] - 1e-6 and a[1] < b[3] - 1e-6 and b[1] < a[3] - 1e-6


def _gap(a: Box, b: Box) -> float:
    across, down = max(a[0] - b[2], b[0] - a[2]), max(a[1] - b[3], b[1] - a[3])
    return max(across, down) if min(across, down) < 0 else math.hypot(across, down)


def _points(tree: List[SExpr]) -> List[List[SExpr]]:
    """Return the nodes of *tree* that are its corners, to read or to move."""
    corners = [node for tag in ("start", "mid", "end", "center") if (node := find(tree, tag))]
    return corners + [node for node in (find(tree, "pts") or [])[1:] if isinstance(node, list) and node[0] == "xy"]


def _layer_of(graphic: FootprintGraphic) -> str:
    return str((find(graphic.raw_tree, "layer") or ["", ""])[1])


def _drawn_on(footprint: Footprint, layer: str) -> List[FootprintGraphic]:
    return [one for one in footprint.graphics if one.tag not in ("fp_text", "zone") and _layer_of(one) == layer]


def _drawing_box(footprint: Footprint, layer: str) -> Optional[Box]:
    boxes: List[Box] = []
    for graphic in _drawn_on(footprint, layer):
        points = [(float(node[1]), float(node[2])) for node in _points(graphic.raw_tree)]
        if graphic.tag == "fp_circle" and len(points) == 2:
            radius = math.dist(*points)
            (x, y), _ = points
            points = [(x - radius, y - radius), (x + radius, y + radius)]
        if points:
            xs, ys = zip(*points)
            boxes.append((min(xs), min(ys), max(xs), max(ys)))
    return _around(boxes)


# --------------------------------------------------------------- drawings


def _shape(tag: str, layer: str, width: float, *nodes: List[SExpr], fill: str = "") -> FootprintGraphic:
    tree: List[SExpr] = [tag, *nodes, ["stroke", ["width", width], ["type", "solid"]]]
    if fill:
        tree.append(["fill", fill])
    return FootprintGraphic.from_tree([*tree, ["layer", QStr(layer)]])


def _line(a: Tuple[float, float], b: Tuple[float, float], layer: str, width: float) -> FootprintGraphic:
    return _shape("fp_line", layer, width, ["start", *map(_mm, a)], ["end", *map(_mm, b)])


def _outline(points: Sequence[Tuple[float, float]], layer: str, width: float, fill: str = "none") -> FootprintGraphic:
    return _shape("fp_poly", layer, width, ["pts", *(["xy", _mm(x), _mm(y)] for x, y in points)], fill=fill)


def _mm(value: float) -> float:
    return round(value, 3) + 0.0


def _body_box(body: Any, pads: Sequence[Pad]) -> Box:
    if body is None:
        return _around(map(_box, pads)) or (0.0, 0.0, 0.0, 0.0)
    if isinstance(body, (str, Mapping)) or len(body) not in (2, 4):
        raise KiCadError("body is [width, height], or [left, top, right, bottom] when it is not in the middle.")
    numbers = [_number(value, "body") for value in body]
    if len(numbers) == 2:
        numbers = [-numbers[0] / 2, -numbers[1] / 2, numbers[0] / 2, numbers[1] / 2]
    left, top, right, bottom = numbers
    if left >= right or top >= bottom:
        raise KiCadError("body is [left, top, right, bottom], and y points down.")
    return left, top, right, bottom


def _first(pads: Sequence[Pad]) -> Optional[Pad]:
    return next((pad for number in ("1", "A1") for pad in pads if pad.number == number), None)


def _draw(footprint: Footprint, body: Box, courtyard: float) -> None:
    """Draw outline, silkscreen and courtyard around the pads and the *body*, in place of what is there."""
    layers = ("F.Fab", "F.SilkS", "F.CrtYd")
    footprint.graphics = [one for one in footprint.graphics if one.tag in ("fp_text", "zone") or _layer_of(one) not in layers]
    pads, first = footprint.pads, _first(footprint.pads)
    boxes = list(map(_box, pads))
    left, top, right, bottom = body

    # The corner at pin 1 is cut off on the outline.
    cut = min(1.0, 0.25 * min(right - left, bottom - top))
    corners = [(left, top), (right, top), (right, bottom), (left, bottom)]
    at_first = min(range(4), key=lambda n: math.dist(corners[n], (first.position.x, first.position.y))) if first else -1
    points: List[Tuple[float, float]] = []
    for number, (x, y) in enumerate(corners):
        if number != at_first:
            points.append((x, y))
            continue
        inward = 1 if x == left else -1, 1 if y == top else -1
        ends = [(x, y + cut * inward[1]), (x + cut * inward[0], y)]
        points += ends if number in (0, 2) else reversed(ends)
    footprint.graphics.append(_outline(points, "F.Fab", _FAB))

    silk = _wider(body, _SILK - 0.01)
    footprint.graphics += [
        _line(a, b, "F.SilkS", _SILK)
        for start, end in (((0, 1), (2, 1)), ((2, 1), (2, 3)), ((2, 3), (0, 3)), ((0, 3), (0, 1)))
        for a, b in _free_of((silk[start[0]], silk[start[1]]), (silk[end[0]], silk[end[1]]), boxes)
    ]
    if first and (mark := _mark(first, pads, boxes, silk)):
        footprint.graphics.append(_outline(mark, "F.SilkS", _SILK, "solid"))
    _put_courtyard(footprint, _around([body, *boxes]) or body, courtyard)


def _put_courtyard(footprint: Footprint, inside: Box, courtyard: float) -> None:
    left, top, right, bottom = _wider(inside, courtyard)
    # Outwards to whole hundredths, so that nothing of the distance is lost.
    left, top, right, bottom = (
        *(math.floor(value * 100 + 1e-6) / 100 for value in (left, top)), *(math.ceil(value * 100 - 1e-6) / 100 for value in (right, bottom)),
    )
    footprint.graphics.append(_shape("fp_rect", "F.CrtYd", _YARD, ["start", left, top], ["end", right, bottom], fill="none"))


def _free_of(
    a: Tuple[float, float], b: Tuple[float, float], boxes: Iterable[Box],
) -> List[Tuple[Tuple[float, float], Tuple[float, float]]]:
    """Return the pieces of a line, straight across or down, that keep their distance from the pads."""
    along = 0 if a[1] == b[1] else 1
    fixed, (low, high) = a[1 - along], sorted((a[along], b[along]))
    pieces = [(low, high)]
    for box in boxes:
        box = _wider(box, _SILK_GAP + _SILK / 2)
        if not box[1 - along] < fixed < box[3 - along]:
            continue
        pieces = [
            piece for start, end in pieces for piece in ((start, min(end, box[along])), (max(start, box[along + 2]), end))
            if piece[1] - piece[0] > 1e-6
        ]
    placed = [((piece[0], fixed), (piece[1], fixed)) if not along else ((fixed, piece[0]), (fixed, piece[1])) for piece in pieces]
    return [piece for piece in placed if math.dist(*piece) >= 0.2]


def _mark(first: Pad, pads: Sequence[Pad], boxes: Sequence[Box], body: Box) -> List[Tuple[float, float]]:
    """Return a small triangle that points at the first pad, on a side where nothing is."""
    left, top, right, bottom = _box(first)
    x, y, size = (left + right) / 2, (top + bottom) / 2, 0.24
    others = [pad for pad in pads if pad is not first and pad.number]
    second = min(others, key=lambda pad: math.dist(tuple(pad.position)[:2], (x, y)), default=None)
    away = [(-1, 0), (0, -1), (1, 0), (0, 1)]
    if second is not None:
        dx, dy = x - second.position.x, y - second.position.y
        away.sort(key=lambda way: -(way[0] * dx + way[1] * dy))
    for across, down in away:
        near = _SILK_GAP + _SILK / 2
        tip = (left - near if across < 0 else right + near if across else x), (top - near if down < 0 else bottom + near if down else y)
        far = tip[0] + across * 2 * size, tip[1] + down * 2 * size
        points = [tip, (far[0] + down * size, far[1] + across * size), (far[0] - down * size, far[1] - across * size)]
        xs, ys = zip(*points)
        around = min(xs), min(ys), max(xs), max(ys)
        if not _touch(_wider(around, _SILK), body) and not any(_touch(_wider(around, near - 0.01), box) for box in boxes):
            return points
    return []


# --------------------------------------------------------------- new ones


def create_footprint(
    name: str, pads: Any, body: Any = None, courtyard: float = _COURTYARD, description: str = "", tags: str = "",
) -> Tuple[Footprint, Dict[str, Any]]:
    """Return the footprint *name* with *pads* and everything that is drawn around them."""
    if not (name := " ".join(str(name).split())) or re.search(r'[:/\\"<>|?*]', name):
        raise KiCadError(f"{name!r} cannot be the name of a footprint.")
    made = _pads_of(pads, "pads")
    if not made:
        raise KiCadError(f"Give pads as a list such as [{_ROW_EXAMPLE}].")
    footprint = Footprint(
        name, description=description, tags=tags, version=NEW_FOOTPRINT_FORMAT, generator="kiassist", pads=made,
        attributes=["smd" if any(pad.type == "smd" for pad in made) and not any(pad.type == "thru_hole" for pad in made) else "through_hole"],
    )
    box = _body_box(body, made)
    _draw(footprint, box, _number(courtyard, "courtyard", 0))
    room = _drawing_box(footprint, "F.CrtYd") or box
    middle = _mm((room[0] + room[2]) / 2)
    small = min(1.0, max(0.25, round((box[2] - box[0]) / 4, 2)))
    for key, text, y, layer in (
        ("Reference", "REF**", room[1] - 1, "F.SilkS"), ("Value", name, room[3] + 1, "F.Fab"),
    ):
        effects = Effects((1.0, 1.0))
        node: List[SExpr] = [
            "property", QStr(key), QStr(text), ["at", middle, _mm(y), 0], ["layer", QStr(layer)],
            ["effects", ["font", ["size", 1, 1], ["thickness", 0.15]]],
        ]
        footprint.properties.append(Property(key, text, Position(middle, _mm(y)), effects, False, node))
    footprint.graphics.append(FootprintGraphic.from_tree([
        "fp_text", "user", QStr("${REFERENCE}"), ["at", _mm((box[0] + box[2]) / 2), _mm((box[1] + box[3]) / 2), 0], ["layer", QStr("F.Fab")],
        ["effects", ["font", ["size", small, small], ["thickness", round(0.15 * small, 3)]]],
    ]))
    answer = described(footprint)
    if body is None:
        answer["note"] = "No body was given, so it was drawn as large as the pads. Give body with the size of the package."
    return footprint, answer


# ---------------------------------------------------------------- changes


def change_footprint(
    footprint: Footprint, pads: Any = (), add_pads: Any = (), remove_pads: Sequence[str] = (), body: Any = None,
    description: Optional[str] = None, tags: Optional[str] = None,
) -> Dict[str, Any]:
    """Change pads of *footprint*.  Courtyard and silkscreen keep the distance that they had."""
    changes = _rows(pads, "pads", '{"numbers": "1-10", "outside": 0.4}', _CHANGES)
    if isinstance(remove_pads, str):
        remove_pads = [remove_pads]
    if not (changes or add_pads or remove_pads or body is not None or description is not None or tags is not None):
        raise KiCadError("Nothing to change was given.")
    inside, room = _inside(footprint), _drawing_box(footprint, "F.CrtYd")
    done: List[str] = []
    for text in remove_pads:
        for number in _numbers(text):
            gone = _pads_named(footprint, number)
            footprint.pads = [pad for pad in footprint.pads if not any(pad is one for one in gone)]
            done.append(f"{number} removed")
    middle = _around(map(_box, footprint.pads)) or (0.0, 0.0, 0.0, 0.0)
    centre = (middle[0] + middle[2]) / 2, (middle[1] + middle[3]) / 2
    # All are looked up first, so that two pads can take each other's number.
    everywhere = list(dict.fromkeys(pad.number for pad in footprint.pads if pad.number))
    found = []
    for row in changes:
        names = everywhere if str(row.get("numbers", "")).strip().lower() == "all" else _numbers(row.get("numbers"))
        found.append((row, [(number, _pads_named(footprint, number)) for number in names]))
    for row, some in found:
        done += _changed(row, some, centre)
    if add_pads:
        more = _pads_of(add_pads, "add_pads")
        footprint.pads += more
        done.append(f"{', '.join(pad.number for pad in more)} added")
    if description is not None:
        footprint.description = description
        done.append("description")
    if tags is not None:
        footprint.tags = tags
        done.append("tags")

    if body is not None:
        margin = _COURTYARD
        if inside and room:
            margin = max(0.1, round(min(inside[0] - room[0], inside[1] - room[1], room[2] - inside[2], room[3] - inside[3]), 3))
        _draw(footprint, _body_box(body, footprint.pads), margin)
        done.append("outline, silkscreen and courtyard drawn anew")
    elif changes or add_pads or remove_pads:
        done += _follow(footprint, inside, room)
    return {"changed": done, **described(footprint)}


def _inside(footprint: Footprint) -> Optional[Box]:
    """Return the box around everything that the courtyard has to keep clear of."""
    outline = _drawing_box(footprint, "F.Fab")
    return _around([*map(_box, footprint.pads), *([outline] if outline else [])])


def _pads_named(footprint: Footprint, number: str) -> List[Pad]:
    found = [pad for pad in footprint.pads if pad.number == number]
    if not found:
        numbers = ", ".join(dict.fromkeys(pad.number for pad in footprint.pads if pad.number))
        raise KiCadError(f"The footprint has no pad {number!r}. Its pads are {numbers[:400] or 'without numbers'}.")
    return found


def _changed(row: Mapping[str, Any], found: Sequence[Tuple[str, List[Pad]]], centre: Tuple[float, float]) -> List[str]:
    """Change the pads of one row, and say what changed."""
    given = {key: value for key, value in row.items() if key != "numbers"}
    if not found or not given:
        raise KiCadError(f"Each entry needs numbers and what to change, such as width, not {dict(row)!r}.")
    new = _numbers(given["new_numbers"]) if "new_numbers" in given else []
    if new and len(new) != len(found):
        raise KiCadError(f"new_numbers has {len(new)} numbers for {len(found)} pads.")
    if len(found) > 1 and "x" in given and "y" in given:
        raise KiCadError("Several pads cannot go to one place. Give move_x and move_y, or an entry for each pad.")
    done = []
    for place, (number, pads) in enumerate(found):
        said = ""
        for pad in pads:
            before = _said(pad)
            _change(pad, given, centre)
            said = said or f"{before} → {_said(pad)}"
            if new:
                pad.number = new[place]
        done.append(f"{number}: {said}" + (f", now {new[place]}" if new and new[place] != number else ""))
    return done


def _change(pad: Pad, given: Mapping[str, Any], centre: Tuple[float, float]) -> None:
    sizes = {"width", "height", "outside", "inside"} & given.keys()
    if pad.shape == "custom" and (sizes or "shape" in given):
        raise KiCadError(f"Pad {pad.number} has a shape of its own. Its size can only be changed in KiCad.")
    x, y, angle = pad.position
    x = _number(given.get("x", x), "x") + _number(given.get("move_x", 0), "move_x")
    y = _number(given.get("y", y), "y") + _number(given.get("move_y", 0), "move_y")
    width = _number(given.get("width", pad.size[0]), "width", 1e-3)
    height = _number(given.get("height", pad.size[1]), "height", 1e-3)
    out, into = (_number(given.get(key, 0), key) for key in ("outside", "inside"))
    if out or into:
        turn = math.radians(angle)
        # The directions of its width and height on the board, where y points down.
        ways = [((math.cos(turn), -math.sin(turn)), 0), ((math.sin(turn), math.cos(turn)), 1)]
        if height > width:
            ways.reverse()
        away = [(way[0] * (x - centre[0]) + way[1] * (y - centre[1]), way, side) for way, side in ways]
        # Along the lead, and across only for a pad such as that of a chip resistor.
        far, way, side = next((one for one in away if abs(one[0]) > 0.01), away[0])
        if abs(far) <= 0.01:
            raise KiCadError(f"Pad {pad.number} is in the middle, so it has no outside. Give width and height for it.")
        sign = math.copysign(1, far)
        x, y = x + sign * way[0] * (out - into) / 2, y + sign * way[1] * (out - into) / 2
        width, height = (width + out + into, height) if side == 0 else (width, height + out + into)
        if min(width, height) <= 0:
            raise KiCadError(f"Nothing would be left of pad {pad.number}.")
    pad.position, pad.size = Position(_mm(x), _mm(y), angle), (_mm(width), _mm(height))
    if "shape" in given:
        if given["shape"] not in SHAPES:
            raise KiCadError(f"The shape of a pad is one of {', '.join(SHAPES)}, not {given['shape']!r}.")
        pad.shape = given["shape"]
        if pad.shape == "roundrect" and pad.raw_tree is not None and find(pad.raw_tree, "roundrect_rratio") is None:
            pad.raw_tree.append(["roundrect_rratio", _ratio(pad.size)])
    if "drill" in given:
        if "thru_hole" not in pad.type:
            raise KiCadError(f"Pad {pad.number} is no through-hole pad. Remove it and add one with a drill.")
        pad.drill = _number(given["drill"], "drill", 1e-3)
    if "layers" in given:
        pad.layers = [given["layers"]] if isinstance(given["layers"], str) else [str(layer) for layer in given["layers"]]


def _said(pad: Pad) -> str:
    return f"{pad.size[0]:g} x {pad.size[1]:g} at {pad.position.x:g}, {pad.position.y:g}" + (f", drill {pad.drill:g}" if pad.drill else "")


def _follow(footprint: Footprint, before: Optional[Box], room: Optional[Box]) -> List[str]:
    """Move the edges of the courtyard with what is inside, and take the silkscreen off the pads."""
    done, after = [], _inside(footprint)
    if after is None:
        return done
    if room is None:
        _put_courtyard(footprint, after, _COURTYARD)
        done.append("courtyard added")
    elif before is not None:
        edges = []
        for side in range(4):
            sign = -1 if side < 2 else 1
            distance = sign * (room[side] - before[side])
            # One that was too small already gets the usual size.
            edges.append(round(after[side] + sign * (distance if distance >= 0.1 else _COURTYARD), 3))
        if any(abs(new - old) > 1e-6 for new, old in zip(edges, room)):
            for graphic in _drawn_on(footprint, "F.CrtYd"):
                for node in _points(graphic.raw_tree):
                    for axis in (0, 1):
                        for side in (axis, axis + 2):
                            if abs(float(node[axis + 1]) - room[side]) < 0.005:
                                node[axis + 1] = edges[side] + 0.0
                                break
            done.append(f"courtyard {_size(room)} → {_size(tuple(edges))}")
    done += _clear_silk(footprint)
    return done


def _clear_silk(footprint: Footprint) -> List[str]:
    boxes, kept, shorter = list(map(_box, footprint.pads)), [], 0
    for graphic in footprint.graphics:
        points = [(float(node[1]), float(node[2])) for node in _points(graphic.raw_tree)]
        straight = graphic.tag == "fp_line" and len(points) == 2 and (points[0][0] == points[1][0] or points[0][1] == points[1][1])
        around = _wider((min(p[0] for p in points), min(p[1] for p in points), max(p[0] for p in points), max(p[1] for p in points)), 0.01) if points else None
        if _layer_of(graphic) != "F.SilkS" or not straight or not any(_touch(around, box) for box in boxes):
            kept.append(graphic)
            continue
        shorter += 1
        width = float((find(find(graphic.raw_tree, "stroke") or [], "width") or ["", _SILK])[1])
        kept += [_line(a, b, "F.SilkS", width) for a, b in _free_of(*points, boxes)]
    footprint.graphics = kept
    return [f"{shorter} lines of the silkscreen cut off at the pads"] if shorter else []


def _size(box: Box) -> str:
    return f"{box[2] - box[0]:.4g} x {box[3] - box[1]:.4g}"


# --------------------------------------------------------------- the answer


def described(footprint: Footprint) -> Dict[str, Any]:
    """Return the size of *footprint* and what is wrong with it, so that nobody has to read it back."""
    pads = [(pad, _box(pad)) for pad in footprint.pads]
    answer: Dict[str, Any] = {"pad_count": len(pads)}
    if copper := _around(box for _, box in pads):
        answer["pads_reach"] = _named(copper)
    if outline := _drawing_box(footprint, "F.Fab"):
        answer["body"] = _named(outline)
    if room := _drawing_box(footprint, "F.CrtYd"):
        answer["courtyard"] = _named(room)
    problems = []
    if not room:
        problems.append("It has no courtyard, so KiCad cannot tell when another part is too close.")
    elif (inside := _inside(footprint)) and any((inside[n] - room[n]) * (1 if n < 2 else -1) < -1e-6 for n in range(4)):
        problems.append("Pads or body reach out of the courtyard.")
    # Those that are close together are close in one direction, so sorting is enough to find them.
    closest = (math.inf, "", "")
    in_order = sorted(pads, key=lambda entry: entry[1][0])
    for place, (one, box) in enumerate(in_order):
        for other, second in in_order[place + 1:]:
            if second[0] - box[2] > min(closest[0], 1.0):
                break
            if one.number != other.number and (gap := _gap(box, second)) < closest[0]:
                closest = (gap, one.number, other.number)
    if closest[0] < math.inf:
        answer["smallest_gap"] = _mm(max(closest[0], 0))
        if closest[0] < 0.1:
            problems.append(f"Pads {closest[1]} and {closest[2]} are {'on top of each other' if closest[0] <= 0 else 'less than 0.1 mm apart'}.")
    for pad, _ in pads:
        if pad.type == "thru_hole" and pad.drill and min(pad.size) - pad.drill < 0.2:
            problems.append(f"Pad {pad.number} has less than 0.1 mm of copper around its hole.")
            break
    if problems:
        answer["problems"] = problems
    return answer


def _named(box: Box) -> Dict[str, float]:
    return dict(zip(("left", "top", "right", "bottom"), map(_mm, box)))
