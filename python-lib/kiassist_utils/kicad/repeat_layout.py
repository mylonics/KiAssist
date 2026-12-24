"""Gives every copy of a sheet the layout that one of them has on the board.

KiCad's own tool for this (Tools > Multi-Channel) needs its dialog, and does
not run without a window.  The parts of two copies belong together by the id
of their symbol, which is the same in each copy of the sheet.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .circuit import reference_key
from .geometry import MM, Box, Point, item_box
from .schematic_edits import EditError

Path = Tuple[str, ...]

#: How far tracks on shared nets may be from the parts and still belong to them.
_AROUND = 1 * MM


@dataclass
class _Copy:
    """One use of a sheet, with the parts of the sheets below it."""

    name: str  #: for example ``/Channel A/``
    parts: Dict[Path, Any]  #: footprints, by the ids from this sheet to the symbol

    def box(self) -> Box:
        area = None
        for footprint in self.parts.values():
            area = item_box(footprint).joined(area)
        return area.grown(_AROUND)


@dataclass(frozen=True)
class _Move:
    """Turns around one point, then moves that point to another."""

    start: Point
    end: Point
    degrees: float

    def __call__(self, point: Any) -> Any:
        from kipy.geometry import Vector2

        # Angles are counterclockwise while y points down.
        angle = math.radians(self.degrees)
        x, y = point.x - self.start[0], point.y - self.start[1]
        return Vector2.from_xy(
            self.end[0] + round(x * math.cos(angle) + y * math.sin(angle)),
            self.end[1] + round(y * math.cos(angle) - x * math.sin(angle)),
        )


def _count(number: int, what: str) -> str:
    return f"{number} {what}{'' if number == 1 else 's'}"


def _reference(footprint: Any) -> str:
    return footprint.reference_field.text.value


def _copies(footprints: Sequence[Any]) -> Dict[Path, _Copy]:
    """Return every sheet with parts on the board, by the ids that lead to it."""
    found: Dict[Path, _Copy] = {}
    for footprint in footprints:
        ids = tuple(part.value for part in footprint.sheet_path.path)
        names = footprint.symbol_sheet_name.strip("/").split("/")
        for depth in range(1, len(ids)):
            name = f"/{'/'.join(names[:depth])}/"
            found.setdefault(ids[:depth], _Copy(name, {})).parts[ids[depth:]] = footprint
    return found


def _named(copies: Dict[Path, _Copy], name: str) -> Path:
    wanted = f"/{name.strip('/')}/"
    for path, copy in copies.items():
        if copy.name == wanted:
            return path
    known = ", ".join(sorted(copy.name for copy in copies.values()))
    raise EditError(
        f"There is no sheet {name!r} with parts on the board. "
        + (f"Sheets: {known}." if known else "All its parts are from the main sheet.")
    )


def _own_nets(copy: _Copy, footprints: Sequence[Any]) -> set:
    """Return the nets that no part outside the sheet is on."""
    inside = {footprint.id.value for footprint in copy.parts.values()}
    nets: Dict[bool, set] = {True: set(), False: set()}
    for footprint in footprints:
        nets[footprint.id.value in inside].update(pad.net.name for pad in footprint.definition.pads if pad.net.name)
    return nets[True] - nets[False]


def _ends(item: Any) -> List[Any]:
    return [getattr(item, name) for name in ("position", "start", "mid", "end") if hasattr(item, name)]


def _same(item: Any) -> Tuple[Any, ...]:
    """Return what makes two tracks or vias the same copper."""
    size = [getattr(item, name, None) for name in ("layer", "width", "diameter", "drill_diameter")]
    return type(item).__name__, item.net.name, *size, frozenset((p.x, p.y) for p in _ends(item))


def _moved(pattern: Sequence[Any], nets: Dict[str, Any], move: _Move) -> Dict[Tuple[Any, ...], Any]:
    """Return copies of tracks and vias in another place, by :func:`_same`."""
    found = {}
    for item in pattern:
        twin = type(item)(item.proto)
        twin.proto.ClearField("id")
        twin.net = nets[item.net.name]
        for name in ("position", "start", "mid", "end"):
            if hasattr(item, name):
                setattr(twin, name, move(getattr(item, name)))
        found[_same(twin)] = twin
    return found


def _net_map(source: _Copy, target: _Copy) -> Dict[str, Any]:
    """Return the net of the target for each net of the source, from the pads."""
    nets: Dict[str, Any] = {}
    for key, footprint in source.parts.items():
        there = {pad.number: pad.net for pad in target.parts[key].definition.pads}
        for pad in footprint.definition.pads:
            if not pad.net.name:
                continue
            net = there.get(pad.number)
            if net is None or nets.setdefault(pad.net.name, net).name != net.name:
                raise EditError(
                    f"{source.name} and {target.name} are not connected in the same way at {_reference(footprint)}. "
                    "Update the board from the schematic first."
                )
    return nets


def repeat_layout(
    board: Any, source: str, targets: Sequence[str] = (), dx: Optional[float] = None, dy: Optional[float] = None,
    notes: Optional[List[str]] = None,
) -> str:
    """Lay out copies of the sheet *source* like it, with its tracks and vias.

    Args:
        source:  Sheet whose layout is finished, for example ``"/Channel A/"``.
        targets: Sheets to lay out.  All other copies of the sheet when empty.
        dx, dy:  Millimetres from one copy to the next.  Without them, the
                 largest part of each copy stays where it is, as it is turned,
                 and the others go around it.
        notes:   Gets what the user should know besides the sentence returned.
    """
    if isinstance(targets, str):
        raise EditError("targets must be a list.")
    footprints = board.get_footprints()
    copies = _copies(footprints)
    start = _named(copies, source)
    original = copies[start]
    if targets:
        chosen = list(dict.fromkeys(_named(copies, name) for name in targets))
        if start in chosen:
            raise EditError(f"{original.name} cannot be a copy of itself.")
    else:
        chosen = [path for path, copy in copies.items() if path != start and copy.parts.keys() & original.parts.keys()]
        chosen.sort(key=lambda path: copies[path].name)
    if not chosen:
        raise EditError(f"The sheet {original.name} is used only once on the board.")
    for path in chosen:
        copy = copies[path]
        if odd := copy.parts.keys() ^ original.parts.keys():
            names = sorted((_reference(copy.parts.get(key) or original.parts[key]) for key in odd), key=reference_key)
            raise EditError(
                f"{copy.name} does not have the same parts as {original.name}: {', '.join(names[:10])}. "
                "Use sheets of the same file, and update the board from the schematic first."
            )
        if locked := sorted((_reference(f) for f in copy.parts.values() if f.locked), key=reference_key):
            raise EditError(f"{', '.join(locked[:10])}: locked. The user has to unlock that in KiCad first.")

    copper = [*board.get_tracks(), *board.get_vias()]
    own, area = _own_nets(original, footprints), original.box()
    shared = {pad.net.name for f in original.parts.values() for pad in f.definition.pads if pad.net.name} - own

    def is_near(item: Any, some: bool = False) -> bool:
        near = [area.left <= p.x <= area.right and area.top <= p.y <= area.bottom for p in _ends(item)]
        return any(near) if some else all(near)

    pattern = [item for item in copper if item.net.name in own or item.net.name in shared and is_near(item)]
    anchor = min(original.parts, key=lambda key: (
        -len(original.parts[key].definition.pads), reference_key(_reference(original.parts[key])),
    ))
    for number, path in enumerate(chosen, 1):
        step = None if dx is None and dy is None else (round((dx or 0) * number * MM), round((dy or 0) * number * MM))
        _lay_out(board, original, copies[path], anchor, step, pattern, copper, footprints)

    if notes is not None:
        leaving = sum(item.net.name in shared and is_near(item, some=True) and not is_near(item) for item in copper)
        if leaving:
            notes.append(
                f"{_count(leaving, 'track')} from the parts of {original.name} to parts outside not repeated."
            )
        zones = [zone for zone in board.get_zones() if not zone.is_rule_area() and area.contains(item_box(zone))]
        if zones:
            notes.append(f"{_count(len(zones), 'copper zone')} in the area of {original.name} not repeated.")
    vias = sum(hasattr(item, "position") for item in pattern)
    names = ", ".join(copies[path].name for path in chosen)
    apart = "" if dx is None and dy is None else f", {dx or 0:g}, {dy or 0:g} mm apart"
    return (
        f"Repeat the layout of {original.name} for {names}{apart}: {_count(len(original.parts), 'part')}, "
        f"{_count(len(pattern) - vias, 'track')} and {_count(vias, 'via')} each"
    )


def _lay_out(
    board: Any, original: _Copy, copy: _Copy, anchor: Path, step: Optional[Point], pattern: Sequence[Any],
    copper: Sequence[Any], footprints: Sequence[Any],
) -> None:
    from kipy.geometry import Angle

    here, there = original.parts[anchor], copy.parts[anchor]
    middle = here.position.x, here.position.y
    turn = there.orientation.degrees - here.orientation.degrees if there.layer == here.layer else 0
    move = as_it_is = _Move(middle, (there.position.x, there.position.y), turn)
    if step is not None:
        move = _Move(middle, (middle[0] + step[0], middle[1] + step[1]), 0)

    nets, own = _net_map(original, copy), _own_nets(copy, footprints)
    new = _moved(pattern, nets, move)
    # On shared nets, only what an earlier repeat has put there is surely of this copy.
    earlier = _moved(pattern, nets, as_it_is).keys() - {_same(item) for item in pattern}
    old = [
        item for item in copper
        if not item.locked and (item.net.name in own or _same(item) in earlier) and _same(item) not in new
    ]
    if old:
        board.remove_items(old)

    placed = []
    for key, model in original.parts.items():
        footprint = copy.parts[key]
        if footprint.layer != model.layer:
            footprint = (board.flip_items(footprint) or [footprint])[0]
        footprint.position = move(model.position)
        footprint.orientation = Angle.from_degrees(model.orientation.degrees + move.degrees)
        placed.append(footprint)
    board.update_items(placed)

    there_already = {_same(item) for item in copper}
    if missing := [twin for key, twin in new.items() if key not in there_already]:
        board.create_items(missing)
