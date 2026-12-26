"""Finds what makes a schematic hard to read: things drawn over each other.

ERC does not look at the drawing.  An assistant that places parts without
seeing them needs to be told when a text ends up under a symbol, or when a wire
runs over a pin, which connects the two without showing it.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Collection, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

from .changeset import Snapshot, sheet_key
from .checks import Issue, cancel_out, new_and_fixed
from .geometry import (
    GRID, Box, Point, field_box, label_box, mm, overlap_depth, page_frame, shown_fields, symbol_outline, symbol_pins,
    text_box,
)

#: How far things have to reach into each other to be reported.  Texts are
#: measured, not drawn, and touching is common in good schematics.
_SLACK = GRID // 4
#: A letter is about this high as a part of the text size.
_LETTERS = 1.0
#: So many crossings make a wire hard to follow.
_MANY_CROSSINGS = 4

#: The findings that only make a drawing less tidy: texts on each other, on a
#: symbol or crossed by a wire.  With all others something can be misread.
UNTIDY = frozenset({-1, -2, -6})

_WIRE, _BUS = 1, 2  # kiapi's SchematicLineType


@dataclass(frozen=True)
class _Drawn:
    """Something on a sheet that takes up room."""

    id: str
    name: str  #: for the user, such as ``"R1"`` or ``"the value of R1"``
    kind: str  #: ``"text"``, ``"label"``, ``"symbol"`` or ``"sheet"``
    points: Tuple[Point, ...]
    box: Box


@dataclass
class _Sheet:
    name: str
    frame: Optional[Box]
    things: List[_Drawn] = field(default_factory=list)
    wires: List[Tuple[str, Point, Point]] = field(default_factory=list)
    joints: Set[Point] = field(default_factory=set)  #: junctions
    #: End, inner end, id and name of each pin.
    pins: List[Tuple[Point, Point, str, str]] = field(default_factory=list)
    supplies: Set[Point] = field(default_factory=set)  #: where power symbols connect


def check_legibility(schematic: Any, changed_ids: Optional[Collection[str]] = None) -> List[Issue]:
    """Return what is hard to read in a schematic that is open in KiCad.

    Args:
        schematic:   The ``kipy`` schematic, for all its sheets.
        changed_ids: Report only problems that one of these items has part in.
    """
    views = [(schematic.for_sheet(sheet), sheet.path.path_human_readable or "/") for sheet in schematic.iter_sheets()]
    return _look_at_all((_read(page_frame(view), view.get_items(), name) for view, name in views), changed_ids)


def new_problems(schematic: Any, before: Snapshot, after: Snapshot, changed_ids: Collection[str]) -> List[Issue]:
    """Return what is hard to read since the items *changed_ids* were added or changed.

    Only looks at sheets with one of them, and only at what was read already.
    """
    touched = {item.sheet for item in after.values() if item.id in changed_ids}
    items: Dict[str, Tuple[List[Any], List[Any]]] = {key: ([], []) for key in touched}
    for which, snapshot in enumerate((before, after)):
        for item in snapshot.values():
            if item.sheet in items:
                items[item.sheet][which].append(item.wrapper)
    was: List[_Sheet] = []
    now: List[_Sheet] = []
    for sheet in schematic.iter_sheets():
        if (key := sheet_key(sheet)) in items:
            frame, name = page_frame(schematic.for_sheet(sheet)), sheet.path.path_human_readable or "/"
            was.append(_read(frame, items[key][0], name))
            now.append(_read(frame, items[key][1], name))
    # A label that is drawn again, and lies on the same one as before, is nothing new.
    return cancel_out(*new_and_fixed(_look_at_all(was), _look_at_all(now, changed_ids)))[0]


def _look_at_all(sheets: Iterable[_Sheet], changed_ids: Optional[Collection[str]] = None) -> List[Issue]:
    issues: List[Issue] = []
    seen: Set[Tuple[int, frozenset]] = set()
    for sheet in sheets:
        for issue in _look_at(sheet):
            # A sheet that is used twice shows the same items on both.
            if issue.key not in seen and (changed_ids is None or not issue.key[1].isdisjoint(changed_ids)):
                seen.add(issue.key)
                issues.append(issue)
    return issues


# --------------------------------------------------------------- reading


def _corners(box: Box) -> Tuple[Point, ...]:
    return (box.left, box.top), (box.right, box.top), (box.right, box.bottom), (box.left, box.bottom)


def _read(frame: Optional[Box], items: Iterable[Any], name: str) -> _Sheet:
    sheet = _Sheet(name, frame)

    def add(item: Any, shown: str, kind: str, box: Optional[Box]) -> None:
        if box is not None:
            sheet.things.append(_Drawn(item.id.value, shown, kind, _corners(box), box))

    for item in items:
        kind = type(item).__name__
        if kind == "SchematicSymbolInstance":
            _read_symbol(sheet, item)
        elif kind == "SchematicLine" and item.type == _WIRE:
            sheet.wires.append((item.id.value, (item.start.x, item.start.y), (item.end.x, item.end.y)))
        elif kind == "Junction":
            sheet.joints.add((item.position.x, item.position.y))
        elif kind in ("LocalLabel", "GlobalLabel", "HierarchicalLabel"):
            text = item.text.value
            if "${" not in text:
                shape = {"LocalLabel": "local", "GlobalLabel": "global"}.get(kind, "hierarchical")
                size = item.text.attributes.size.x or GRID
                box = label_box(shape, text, (item.position.x, item.position.y), item.spin_style, size)
                add(item, f"the label {text}", "label", box)
        elif kind == "SchematicText" and "${" not in item.text.value:
            first = item.text.value.strip().split("\n")[0]
            add(item, f"the text \"{first[:30]}\"", "text", text_box(item.text, height=_LETTERS))
        elif kind == "SheetSymbol":
            x, y = item.position.x, item.position.y
            add(item, f"the sheet {item.name_field.text.value}", "sheet", Box(x, y, x + item.size.x, y + item.size.y))
    return sheet


def _read_symbol(sheet: _Sheet, symbol: Any) -> None:
    identity, reference = symbol.id.value, symbol.reference
    is_power = reference.startswith("#")
    shown = f"the {symbol.value} symbol" if is_power else reference
    body = symbol_outline(symbol)
    if len(body) > 1:
        sheet.things.append(_Drawn(identity, shown, "symbol", tuple(body), Box.around(body)))
    inside = Box.around(body) if body else None
    for pin in symbol_pins(symbol):
        if pin.active:
            if is_power:
                sheet.supplies.add(pin.position)
            inner = _inner_end(pin.position, pin.outward, inside)
            sheet.pins.append((pin.position, inner, identity, f"{reference} pin {pin.number}"))
    for item in shown_fields(symbol):
        if "${" in item.text.value:
            continue  # KiCad shows something else, of a length unknown here
        named = {"Reference": "the reference of", "Value": "the value of"}.get(item.name, f"the field {item.name} of")
        box = field_box(symbol, item, height=_LETTERS)
        if box is not None:
            whose = shown if is_power else f"{named} {reference}"
            sheet.things.append(_Drawn(identity, whose, "text", _corners(box), box))


def _inner_end(end: Point, outward: Point, body: Optional[Box]) -> Point:
    """Return where the line of a pin meets the body of its symbol."""
    if body is None:
        return end
    x, y = end
    if outward[0]:
        x = body.right if outward[0] > 0 else body.left
        return (x, y) if (end[0] - x) * outward[0] > 0 else end
    y = body.bottom if outward[1] > 0 else body.top
    return (x, y) if (end[1] - y) * outward[1] > 0 else end


# -------------------------------------------------------------- checking


def _pairs(first: Sequence[_Drawn], second: Sequence[_Drawn]) -> Iterator[Tuple[_Drawn, _Drawn]]:
    """Return what may overlap, each pair once."""
    marked = sorted(
        (thing.box.left, group, number, thing)
        for group, things in enumerate((first, second)) for number, thing in enumerate(things)
    )
    open_: Tuple[List[_Drawn], List[_Drawn]] = ([], [])
    for left, group, _, thing in marked:
        for waiting in open_:
            waiting[:] = [other for other in waiting if other.box.right > left]
        for other in open_[1 - group]:
            if other.box.top < thing.box.bottom and thing.box.top < other.box.bottom:
                yield (thing, other) if group == 0 else (other, thing)
        open_[group].append(thing)


def _look_at(sheet: _Sheet) -> Iterator[Issue]:
    texts = [thing for thing in sheet.things if thing.kind in ("text", "label")]
    solids = [thing for thing in sheet.things if thing.kind in ("symbol", "sheet")]

    def issue(rule: int, message: str, at: Point, names: Iterable[str], *ids: str) -> Issue:
        key = rule, frozenset(ids)
        return Issue("warning", message, tuple(names), tuple(ids), mm(at[0]), mm(at[1]), sheet.name, key)

    # ------------------------------------------------ texts and symbols
    done: Set[frozenset] = set()
    for one, other in _pairs(texts, texts):
        pair = frozenset((id(one), id(other)))
        if one is not other and pair not in done and overlap_depth(one.points, other.points) > _SLACK:
            done.add(pair)
            one, other = sorted((one, other), key=lambda thing: thing.name)
            yield issue(-1, "Texts overlap", _middle(one.box), (one.name, other.name), one.id, other.id)
    for text, solid in _pairs(texts, solids):
        # Values are often written inside the symbol they belong to.
        if text.id != solid.id and overlap_depth(text.points, solid.points) > _SLACK:
            message = f"A text is on top of a {solid.kind}"
            yield issue(-2, message, _middle(text.box), (text.name, solid.name), text.id, solid.id)
    for one, other in _pairs(solids, solids):
        pair = frozenset((id(one), id(other)))
        if one.id != other.id and pair not in done and overlap_depth(one.points, other.points) > _SLACK * 2:
            done.add(pair)
            one, other = sorted((one, other), key=lambda thing: thing.name)
            yield issue(-3, "Symbols overlap", _middle(one.box), (one.name, other.name), one.id, other.id)

    # ---------------------------------------------------------- the page
    if sheet.frame is not None:
        for thing in sheet.things:
            if not sheet.frame.contains(thing.box):
                yield issue(-4, "This is outside of the page frame", _middle(thing.box), (thing.name,), thing.id)

    yield from _look_at_wires(sheet, texts, solids, issue)


def _look_at_wires(sheet: _Sheet, texts: List[_Drawn], solids: List[_Drawn], issue: Any) -> Iterator[Issue]:
    lines = [_Drawn(wire_id, "a wire", "wire", (a, b), Box.around((a, b)).grown(1)) for wire_id, a, b in sheet.wires]
    for wire, solid in _pairs(lines, solids):
        if overlap_depth(wire.points, solid.points) > _SLACK * 2:
            middle = _middle(wire.box.common(solid.box))
            yield issue(-5, f"A wire runs through a {solid.kind}", middle, (solid.name,), wire.id, solid.id)
    for wire, text in _pairs(lines, texts):
        if text.kind == "text" and _strikes(wire.points, text.box):
            yield issue(-6, "A wire runs through a text", _middle(text.box), (text.name,), wire.id, text.id)

    # KiCad also connects a wire to the pins it only passes.  Without a
    # junction nobody can see that.
    ends = {end for _, a, b in sheet.wires for end in (a, b)}
    stems = [
        _Drawn(owner, name, "pin", (end, inner), Box.around((end, inner)).grown(1))
        for end, inner, owner, name in sheet.pins
    ]
    for wire, pin in _pairs(lines, stems):
        end, (a, b) = pin.points[0], wire.points
        if end in (a, b):
            if _runs_along(wire.points, pin.points):
                yield issue(-5, "A wire runs along a pin into the symbol", end, (pin.name,), wire.id, pin.id)
        elif _between(end, a, b) and end not in sheet.joints and end not in ends:
            message = "A wire runs over a pin and connects to it without a dot"
            yield issue(-7, message, end, (pin.name,), wire.id, pin.id)

    # Supply rails cross the wires of a connector in many good schematics.
    rails = _wired_to(sheet, sheet.supplies)
    lines = [wire for wire in lines if wire.id not in rails]
    crossings: Dict[str, int] = defaultdict(int)
    for one, other in _pairs([w for w in lines if _runs(w, 1)], [w for w in lines if _runs(w, 0)]):
        (x1, y), (x2, _) = one.points
        (x, y1), (_, y2) = other.points
        if min(x1, x2) < x < max(x1, x2) and min(y1, y2) < y < max(y1, y2) and (x, y) not in sheet.joints:
            crossings[one.id] += 1
            crossings[other.id] += 1
    for wire in lines:
        if crossings[wire.id] >= _MANY_CROSSINGS:
            message = f"A wire crosses {crossings[wire.id]} others. Labels on its ends would be clearer"
            yield issue(-8, message, _middle(wire.box), (), wire.id)


def _wired_to(sheet: _Sheet, starts: Collection[Point]) -> Set[str]:
    """Return the wires that are connected to one of *starts* on this sheet."""
    wires_at: Dict[Point, List[Tuple[str, Point, Point]]] = defaultdict(list)
    for wire in sheet.wires:
        points = {wire[1], wire[2], *(joint for joint in sheet.joints if _between(joint, wire[1], wire[2]))}
        for point in points:
            wires_at[point].append((wire[0], wire[1], wire[2]))
    found: Set[str] = set()
    waiting = [point for point in wires_at if point in starts]
    while waiting:
        for wire_id, a, b in wires_at[waiting.pop()]:
            if wire_id not in found:
                found.add(wire_id)
                waiting += [a, b, *(joint for joint in sheet.joints if _between(joint, a, b))]
    return found


def _middle(box: Box) -> Point:
    return (box.left + box.right) // 2, (box.top + box.bottom) // 2


def _runs(wire: _Drawn, axis: int) -> bool:
    """True when *wire* keeps its y (*axis* 1) or its x (*axis* 0)."""
    return wire.points[0][axis] == wire.points[1][axis]


def _between(point: Point, a: Point, b: Point) -> bool:
    """True when *point* is on the wire from *a* to *b*, but not one of its ends."""
    if point in (a, b) or (b[0] - a[0]) * (point[1] - a[1]) != (b[1] - a[1]) * (point[0] - a[0]):
        return False
    return min(a[0], b[0]) <= point[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= point[1] <= max(a[1], b[1])


def _runs_along(wire: Sequence[Point], pin: Sequence[Point]) -> bool:
    """True when *wire* starts at the end of *pin* and goes towards its symbol."""
    end, inner = pin
    far = wire[1] if wire[0] == end else wire[0]
    along = (far[0] - end[0]) * (inner[0] - end[0]) + (far[1] - end[1]) * (inner[1] - end[1])
    across = (far[0] - end[0]) * (inner[1] - end[1]) - (far[1] - end[1]) * (inner[0] - end[0])
    return across == 0 and along > 0


def _strikes(wire: Sequence[Point], text: Box) -> bool:
    """True when *wire* runs through the letters of a text, not just past them."""
    return overlap_depth(wire, _corners(text)) > _SLACK
