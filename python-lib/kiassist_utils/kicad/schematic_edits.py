"""The edits a model can ask for on a schematic.

Each edit is a small dictionary such as
``{"action": "connect", "pins": ["C12.1"], "net": "+3V3"}``.  They are made
one after the other on a copy of the design, so an edit can use what an
earlier one added.  Positions are in millimetres, as KiCad shows them.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from ..cancellation import Cancelled, is_cancelled
from .changeset import SheetKey, sheet_key
from .geometry import GRID, MM, Box, Pin, Point, drawing_box, item_box, mm, snap, symbol_box, symbol_pins, turned
from .session import KiCadError


class EditError(KiCadError):
    """An edit that cannot be made, said so that the model can correct it."""


#: ``action: (required, optional)`` keys.
EDITS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "add_symbol": (("lib_id",), ("name", "near", "x", "y", "rotation", "mirror", "unit", "reference", "value", "footprint", "fields", "dnp", "sheet")),
    "edit_symbol": (("reference",), ("new_reference", "value", "footprint", "fields", "dnp")),
    "move_symbol": (("reference",), ("x", "y", "rotation", "mirror", "unit")),
    "connect": (("pins",), ("net",)),
    "add_wire": (("points",), ("sheet",)),
    "add_label": (("text",), ("x", "y", "pin", "kind", "shape", "direction", "sheet")),
    "add_no_connect": (("pins",), ()),
    "remove": ((), ("references", "ids")),
}

_ORIENTATIONS = {0: 1, 90: 2, 180: 3, 270: 4}
_DIRECTIONS = {"left": 1, "up": 2, "right": 3, "down": 4}
_OUTWARD = {(-1, 0): 1, (0, -1): 2, (1, 0): 3, (0, 1): 4}
_SHAPES = {"input": 1, "output": 2, "bidirectional": 3, "tri_state": 4, "passive": 5}
_PAGE_SIZES_MM = {
    1: (210, 148), 2: (297, 210), 3: (420, 297), 4: (594, 420), 5: (841, 594), 6: (1189, 841),
    7: (279.4, 215.9), 8: (431.8, 279.4), 9: (558.8, 431.8), 10: (863.6, 558.8), 11: (1117.6, 863.6),
    12: (812.8, 812.8), 13: (279.4, 215.9), 14: (355.6, 215.9), 15: (431.8, 279.4),
}

PinNets = Dict[Tuple[str, str], str]


def _power_types() -> Tuple[int, ...]:
    from kipy.proto.schematic import schematic_types_pb2 as types

    return tuple(
        number for name, number in types.SchematicSymbolType.items() if "POWER" in name
    )


def reference_key(reference: str) -> Tuple[str, int]:
    """Sort ``R2`` before ``R10``."""
    match = re.fullmatch(r"(.*?)(\d*)", reference)
    return match[1], int(match[2] or 0)


def pin_nets(schematic: Any) -> PinNets:
    """Return the net of every pin, by reference and pin number."""
    names: Dict[Tuple[SheetKey, str], str] = {}
    for net in schematic.get_netlist():
        for part in net.sheets:
            key = sheet_key(part.path)
            for item in part.items:
                names[key, item.value] = net.name
    nets: PinNets = {}
    for symbol in schematic.get_symbols():
        key = sheet_key(symbol.path)
        for pin in symbol.definition.pins:
            if (name := names.get((key, pin.id.value))) is not None:
                nets[symbol.reference, pin.number] = name
    return nets


def joined_nets(before: PinNets, after: PinNets) -> List[Tuple[str, ...]]:
    """Return the nets that were separate before and are one net now."""
    sources: Dict[str, set] = defaultdict(set)
    sizes: Dict[str, int] = defaultdict(int)
    for net in before.values():
        sizes[net] += 1
    for pin, net in after.items():
        old = before.get(pin)
        # A net with a single pin is just that pin being connected.
        if old and sizes[old] > 1:
            sources[net].add(old)
    return sorted(tuple(sorted(old)) for old in sources.values() if len(old) > 1)


class SchematicEditor:
    """Makes edits on the copy of a schematic that is open without a window."""

    def __init__(self, kicad: Any, schematic: Any, default_sheet: str = "/") -> None:
        self._kicad = kicad
        self._schematic = schematic
        self._sheets = {sheet.path.path_human_readable or "/": sheet for sheet in schematic.iter_sheets()}
        self._default_sheet = default_sheet if default_sheet in self._sheets else "/"
        self._symbols: Optional[List[Any]] = None
        #: References of new parts, by the name the edits use for them.
        self._names: Dict[str, str] = {}
        #: Things the user should know that are not errors.
        self.notes: List[str] = []
        self._handlers: Dict[str, Callable[..., str]] = {
            name: getattr(self, f"_{name}") for name in EDITS
        }

    # ------------------------------------------------------------- running

    def run(self, edits: Sequence[Dict[str, Any]]) -> List[str]:
        """Make *edits* in order and return a sentence for each."""
        done = []
        for number, edit in enumerate(edits, start=1):
            if is_cancelled():
                raise Cancelled("Stopped by the user.")
            try:
                done.append(self._run_one(edit))
            except EditError as exc:
                action = edit.get("action", "?") if isinstance(edit, dict) else "?"
                raise EditError(f"Change {number} ({action}): {exc}") from None
        return done

    def _run_one(self, edit: Dict[str, Any]) -> str:
        from kipy.errors import KiCadError as KipyError

        arguments = check_edit(edit, EDITS)
        try:
            return self._handlers[edit["action"]](**arguments)
        except KipyError as exc:
            raise EditError(exc.raw_message or str(exc)) from exc
        finally:
            self._symbols = None

    # ------------------------------------------------------------- finding

    @property
    def symbols(self) -> List[Any]:
        if self._symbols is None:
            self._symbols = list(self._schematic.get_symbols())
        return self._symbols

    def _sheet_name(self, sheet: Optional[str]) -> str:
        if sheet is None:
            return self._default_sheet
        for name in (sheet, f"/{sheet.strip('/')}/"):
            if name in self._sheets:
                return name
        raise EditError(f"There is no sheet {sheet!r}. The sheets are {', '.join(self._sheets)}.")

    def _view(self, sheet: str) -> Any:
        return self._schematic.for_sheet(self._sheets[sheet])

    def _sheet_of(self, symbol: Any) -> str:
        key = sheet_key(symbol.path)
        return next(name for name, sheet in self._sheets.items() if sheet_key(sheet) == key)

    def _find(self, reference: str) -> List[Any]:
        """Return the placed units of a part."""
        reference = self._names.get(reference, reference)
        found = [s for s in self.symbols if s.reference == reference]
        if not found:
            prefix = reference_key(reference)[0]
            close = sorted({s.reference for s in self.symbols if reference_key(s.reference)[0] == prefix}, key=reference_key)
            hint = f" Parts with that prefix: {', '.join(close[:30])}." if close else ""
            raise EditError(f"There is no part {reference!r}.{hint}")
        return found

    def _pin(self, name: str) -> Tuple[Any, Pin]:
        """Resolve ``"U1.5"`` or ``"U1.SDA"``."""
        match = re.fullmatch(r"\s*([^.:\s]+)[.:](.+?)\s*", str(name))
        if not match:
            raise EditError(f"Write a pin as REFERENCE.PIN, for example \"U1.5\", not {name!r}.")
        units = self._find(match[1])
        pins = [(unit, pin) for unit in units for pin in symbol_pins(unit) if pin.active]
        for key in (lambda p: p.number, lambda p: p.name):
            found = [(unit, pin) for unit, pin in pins if key(pin) == match[2]]
            if len({pin.position for _, pin in found}) == 1:
                return found[0]
            if found:
                numbers = ", ".join(pin.number for _, pin in found)
                raise EditError(f"{match[1]} has several pins named {match[2]}. Use the number: {numbers}.")
        listing = ", ".join(f"{p.number} ({p.name})" if p.name and p.name != "~" else p.number for _, p in pins[:80])
        raise EditError(f"{match[1]} has no pin {match[2]!r} on a placed unit. Its pins are {listing}.")

    def _shown(self, name: str) -> str:
        """Return a part or pin with the reference the part got."""
        part, *pin = re.split(r"(?=[.:])", name, maxsplit=1)
        return self._names.get(part, part) + "".join(pin)

    # -------------------------------------------------------------- places

    def _page(self, view: Any) -> Optional[Box]:
        page = view.get_page_settings().proto
        width, height = _PAGE_SIZES_MM.get(page.page_size, (0, 0))
        if page.HasField("user_page_size") and page.user_page_size.x_nm:
            width, height = page.user_page_size.x_nm / MM, page.user_page_size.y_nm / MM
        elif page.orientation == 2:  # portrait
            width, height = height, width
        # KiCad's frame and title block border.
        return Box(0, 0, int(width * MM), int(height * MM)).grown(-12 * MM) if width else None

    def _free_place(self, sheet: str, anchor: Any, area: Box) -> Point:
        """Return a place for something of size *area* close to *anchor*."""
        view = self._view(sheet)
        taken = [box for item in view.get_items() if (box := item_box(item)) is not None]
        page = self._page(view)
        start = (snap(anchor.position.x), snap(anchor.position.y))
        steps = [
            (dx, dy) for dx in range(-30, 31) for dy in range(-30, 31) if dx or dy
        ]
        # Beside the part reads better than above or below it.
        steps.sort(key=lambda s: (s[0] ** 2 + 2 * s[1] ** 2, s[0] < 0, s[1] < 0))
        for dx, dy in steps:
            x, y = start[0] + dx * 2 * GRID, start[1] + dy * 2 * GRID
            wanted = area.moved(x, y).grown(2 * GRID)
            if page and not page.contains(wanted):
                continue
            if not any(wanted.overlaps(box) for box in taken):
                return x, y
        raise EditError(f"There is no free space near {anchor.reference}. Give x and y instead.")

    def _next_reference(self, prefix: str) -> str:
        used = {reference_key(s.reference)[1] for s in self.symbols if reference_key(s.reference)[0] == prefix}
        number = 1
        while number in used:
            number += 1
        return f"{prefix}{number:02d}" if prefix.startswith("#") else f"{prefix}{number}"

    # --------------------------------------------------------------- edits

    def _add_symbol(
        self, lib_id: str, name: str = "", near: str = "", x: Optional[float] = None, y: Optional[float] = None,
        rotation: float = 0, mirror: str = "", unit: int = 1, reference: str = "", value: Optional[str] = None,
        footprint: Optional[str] = None, fields: Optional[Dict[str, str]] = None, dnp: Optional[bool] = None,
        sheet: Optional[str] = None,
    ) -> str:
        from kipy.errors import KiCadError as KipyError

        if ":" not in lib_id:
            raise EditError(f"lib_id must be LIBRARY:SYMBOL, for example \"Device:R\", not {lib_id!r}.")
        try:
            definition = self._kicad.get_library_symbol(lib_id)
        except KipyError as exc:
            raise EditError(
                f"The library symbol {lib_id!r} was not found. Use library_search to find the right one."
            ) from exc
        anchor = self._find(near)[0] if near else None
        sheet_name = self._sheet_of(anchor) if anchor is not None and sheet is None else self._sheet_name(sheet)
        turns = _quarter_turns(rotation)
        if not 1 <= unit <= max(definition.unit_count, 1):
            raise EditError(f"{lib_id} has {definition.unit_count} units, not a unit {unit}.")

        if x is not None and y is not None:
            position = snap(x * MM), snap(y * MM)
        elif anchor is not None:
            position = self._free_place(sheet_name, anchor, _turned_box(drawing_box(definition, unit), turns))
        else:
            raise EditError("Say where: give x and y, or near a part.")

        if reference:
            clash = [s for s in self.symbols if s.reference == reference and (s.unit == unit or definition.unit_count < 2)]
            if clash:
                raise EditError(f"{reference} is already used. Leave reference out to get the next free one.")
        else:
            reference = self._next_reference(definition.reference_field.text.value.rstrip("?") or "U")

        symbol = self._place(sheet_name, lib_id, position, turns, unit, reference)
        if name:
            self._names[name] = reference
        changed = False
        if mirror:
            changed |= _set_mirror(symbol, mirror)
        changed |= _set_fields(symbol, value=value, footprint=footprint, fields=fields, dnp=dnp)
        if changed:
            self._update(sheet_name, [symbol])
        copies = [n for n, s in self._sheets.items() if s.filename == self._sheets[sheet_name].filename and n != sheet_name]
        if copies:
            self.notes.append(
                f"The sheet {sheet_name} is also used as {', '.join(copies)}, so {reference} appears there too "
                "and needs a reference on each. Run Tools > Annotate Schematic in KiCad."
            )
        self._join_wires(sheet_name, [pin.position for pin in symbol_pins(symbol) if pin.active])
        shown = f" ({symbol.value})" if symbol.value else ""
        where = f"near {self._shown(near)}" if anchor is not None and x is None else f"at {mm(position[0])}, {mm(position[1])}"
        return f"Add {reference}{shown} from {lib_id} {where}" + (f" on {sheet_name}" if sheet_name != "/" else "")

    def _place(self, sheet: str, lib_id: str, position: Point, turns: int, unit: int, reference: str) -> Any:
        from kipy.geometry import Vector2

        view = self._view(sheet)
        symbol = view.place_symbol_from_library(
            lib_id, Vector2.from_xy(*position), orientation=turns + 1, unit=unit, reference=reference,
        )
        self._symbols = None
        return view.get_items_by_id(symbol.id)[0]

    def _update(self, sheet: str, symbols: Iterable[Any]) -> None:
        copies = []
        for symbol in symbols:
            copy = type(symbol)(symbol.proto)
            copy.proto.ClearField("definition")  # see changeset._sendable
            copies.append(copy)
        self._view(sheet).update_items(copies)
        self._symbols = None

    def _edit_symbol(
        self, reference: str, new_reference: str = "", value: Optional[str] = None, footprint: Optional[str] = None,
        fields: Optional[Dict[str, str]] = None, dnp: Optional[bool] = None,
    ) -> str:
        units = self._find(reference)
        if new_reference and any(s.reference == new_reference for s in self.symbols):
            raise EditError(f"{new_reference} is already used.")
        changes = {"value": value, "footprint": footprint, **(fields or {})}
        for symbol in units:
            before = symbol.proto.SerializeToString()
            _set_fields(symbol, value=value, footprint=footprint, fields=fields, dnp=dnp)
            if new_reference:
                _set_text(symbol, "reference_field", new_reference)
            if symbol.proto.SerializeToString() != before:
                self._update(self._sheet_of(symbol), [symbol])
        said = [f"{name} to {text or 'empty'}" for name, text in changes.items() if text is not None]
        if new_reference:
            said.append(f"reference to {new_reference}")
        if dnp is not None:
            said.append("do not populate" if dnp else "populate")
        if not said:
            raise EditError("Nothing to change was given.")
        return f"Set {reference} {', '.join(said)}"

    def _move_symbol(
        self, reference: str, x: Optional[float] = None, y: Optional[float] = None,
        rotation: Optional[float] = None, mirror: Optional[str] = None, unit: Optional[int] = None,
    ) -> str:
        from kipy.geometry import Vector2

        units = self._find(reference)
        if unit is not None:
            units = [s for s in units if s.unit == unit]
        if len(units) != 1:
            raise EditError(f"{reference} has {len(units)} matching units. Say which with unit.")
        symbol = units[0]
        sheet = self._sheet_of(symbol)
        old = [pin.position for pin in symbol_pins(symbol) if pin.active]
        wires = self._wires(self._view(sheet))
        attached = sum(1 for w in wires for end in w if end in old)
        if x is not None or y is not None:
            target = (
                snap(x * MM) if x is not None else symbol.position.x,
                snap(y * MM) if y is not None else symbol.position.y,
            )
            dx, dy = target[0] - symbol.position.x, target[1] - symbol.position.y
            for name in ("reference_field", "value_field", "footprint_field", "datasheet_field", "description_field"):
                _shift(symbol, name, dx, dy)
            shifted = []
            for field in symbol.user_fields:
                text = field.text
                text.position = Vector2.from_xy(text.position.x + dx, text.position.y + dy)
                field.text = text
                shifted.append(field)
            symbol.user_fields = shifted
            symbol.position = Vector2.from_xy(*target)
        if rotation is not None:
            transform = symbol.transform
            transform.orientation = _quarter_turns(rotation) + 1
            symbol.transform = transform
        if mirror is not None:
            _set_mirror(symbol, mirror)
        self._update(sheet, [symbol])
        if attached:
            ends = "1 wire end" if attached == 1 else f"{attached} wire ends"
            self.notes.append(f"Wires do not follow {reference}; {ends} stayed where its pins were.")
        self._join_wires(sheet, [pin.position for pin in symbol_pins(symbol) if pin.active])
        return f"Move {reference} to {mm(symbol.position.x)}, {mm(symbol.position.y)}"

    def _connect(self, pins: Sequence[str], net: str = "") -> str:
        if isinstance(pins, str) or not pins:
            raise EditError('pins must be a list, for example ["R1.2", "C3.1"].')
        found = [self._pin(name) for name in pins]
        if net:
            for symbol, pin in found:
                self._name_net(self._sheet_of(symbol), pin, net)
            return f"Connect {', '.join(map(self._shown, pins))} to {net}"
        if len(found) < 2:
            raise EditError("Give two or more pins, or the net to connect the pin to.")
        sheets = {self._sheet_of(symbol) for symbol, _ in found}
        if len(sheets) > 1:
            raise EditError("These pins are on different sheets. Give a net to connect them by name.")
        for (_, a), (_, b) in zip(found, found[1:]):
            self._wire_pins(next(iter(sheets)), a, b)
        return f"Connect {' to '.join(map(self._shown, pins))}"

    def _name_net(self, sheet: str, pin: Pin, net: str) -> None:
        """Give the net at *pin* a name, drawn the way this design does it."""
        local = net.rsplit("/", 1)[-1] if net.startswith("/") else net
        power = self._power_symbol(net)
        if power:
            self._add_power(sheet, pin, power)
            return
        kinds = {
            type(label).__name__ for name in self._sheets for label in self._view(name).get_labels()
            if label.text.value == net and type(label).__name__ == "GlobalLabel"
        }
        self._label(sheet, local, pin.position, "global" if kinds else "local", _OUTWARD.get(pin.outward, 3), "passive")

    def _power_symbol(self, net: str) -> str:
        """Return the library symbol that stands for the supply *net*, or ``""``."""
        from kipy.errors import KiCadError as KipyError

        power = _power_types()
        for symbol in self.symbols:
            if symbol.definition.type in power and symbol.value == net and symbol.definition.id.library:
                return f"{symbol.definition.id.library}:{symbol.definition.id.name}"
        try:
            self._kicad.get_library_symbol(f"power:{net}")
        except KipyError:
            return ""
        return f"power:{net}"

    def _add_power(self, sheet: str, pin: Pin, lib_id: str) -> None:
        definition = self._kicad.get_library_symbol(lib_id)
        box = drawing_box(definition)
        natural = (0, 1) if box.bottom > -box.top else (0, -1)
        end = pin.position
        if pin.outward[1]:
            turns = 0 if pin.outward == natural else 2
        else:
            # Beside a part the symbol stays upright, on a short wire.
            turns = 0
            end = (end[0] + pin.outward[0] * 2 * GRID, end[1])
            self._add_wires(sheet, [(pin.position, end)])
        self._place(sheet, lib_id, end, turns, 1, self._next_reference("#PWR"))
        self._join_wires(sheet, [end])

    def _wire_pins(self, sheet: str, a: Pin, b: Pin) -> None:
        """Draw a wire between two pins that touches nothing else."""
        if a.position == b.position:
            return
        before = pin_nets(self._schematic)
        ends = {self._pin_key(a), self._pin_key(b)}
        own_nets = {before.get(end) for end in ends}
        # The pins that may be on the net afterwards.
        expected = ends | {pin for pin, net in before.items() if net in own_nets}

        view = self._view(sheet)
        parts = [symbol_box(s).grown(-GRID // 4) for s in self.symbols if self._sheet_of(s) == sheet]
        routes = sorted(_routes(a, b), key=lambda route: (_crossings(route, parts), len(route)))
        touched: set = set()
        for route in routes[:12]:
            wires = self._add_wires(sheet, list(zip(route, route[1:])))
            after = pin_nets(self._schematic)
            touched = {pin for pin, net in after.items() if net == after.get(self._pin_key(a))} - expected
            if not touched and after.get(self._pin_key(a)) == after.get(self._pin_key(b)):
                return
            view.remove_items(wires)
        others = ", ".join(".".join(pin) for pin in sorted(touched)[:6])
        raise EditError(
            f"There is no simple wire between these pins that does not touch {others or 'something else'}. "
            "Connect them with a net name instead."
        )

    def _pin_key(self, pin: Pin) -> Tuple[str, str]:
        for symbol in self.symbols:
            for candidate in symbol_pins(symbol):
                if candidate.id == pin.id and candidate.position == pin.position:
                    return symbol.reference, pin.number
        return "", pin.number

    # --------------------------------------------------------------- wires

    @staticmethod
    def _wires(view: Any) -> List[Tuple[Point, Point]]:
        return [
            ((line.start.x, line.start.y), (line.end.x, line.end.y))
            for line in view.get_lines() if line.type == 1  # SLT_WIRE
        ]

    def _add_wires(self, sheet: str, segments: Sequence[Tuple[Point, Point]]) -> List[Any]:
        from kipy.geometry import Vector2
        from kipy.schematic_types import SchematicLine

        lines = []
        for start, end in segments:
            if start == end:
                continue
            line = SchematicLine()
            line.start, line.end, line.type = Vector2.from_xy(*start), Vector2.from_xy(*end), 1
            lines.append(line)
        made = list(self._view(sheet).create_items(lines))
        made += self._join_wires(sheet, [point for segment in segments for point in segment])
        return made

    def _join_wires(self, sheet: str, points: Iterable[Point]) -> List[Any]:
        """Add the junctions KiCad's editor would add at *points*."""
        from kipy.geometry import Vector2
        from kipy.schematic_types import Junction

        view = self._view(sheet)
        wires = self._wires(view)
        have = {(j.position.x, j.position.y) for j in view.get_junctions()}
        pins = [pin.position for s in self.symbols if self._sheet_of(s) == sheet for pin in symbol_pins(s) if pin.active]
        needed = []
        for point in dict.fromkeys(points):
            ends = sum(point in wire for wire in wires) + (1 if point in pins else 0)
            through = sum(_inside(point, wire) for wire in wires)
            if point not in have and through and ends + 2 * through >= 3 or point not in have and ends >= 3:
                junction = Junction()
                junction.position = Vector2.from_xy(*point)
                needed.append(junction)
        return list(view.create_items(needed)) if needed else []

    def _add_wire(self, points: Sequence[Any], sheet: Optional[str] = None) -> str:
        if isinstance(points, str) or len(points) < 2:
            raise EditError('points must be a list of at least two, each [x, y] or a pin such as "R1.2".')
        pins = [self._pin(p) for p in points if isinstance(p, str)]
        name = self._sheet_of(pins[0][0]) if pins and sheet is None else self._sheet_name(sheet)
        ends = {end for wire in self._wires(self._view(name)) for end in wire}
        ends |= {pin.position for s in self.symbols if self._sheet_of(s) == name for pin in symbol_pins(s)}
        path = [self._pin(p)[1].position if isinstance(p, str) else _to_point(p, ends) for p in points]
        for a, b in zip(path, path[1:]):
            if a[0] != b[0] and a[1] != b[1]:
                raise EditError(f"Draw wires level or upright. Add a corner between {mm(a[0])}, {mm(a[1])} and {mm(b[0])}, {mm(b[1])}.")
        self._add_wires(name, list(zip(path, path[1:])))
        return "Draw a wire " + " to ".join(self._shown(p) if isinstance(p, str) else f"{mm(q[0])}, {mm(q[1])}" for p, q in zip(points, path))

    def _add_label(
        self, text: str, x: Optional[float] = None, y: Optional[float] = None, pin: str = "", kind: str = "local",
        shape: str = "passive", direction: str = "", sheet: Optional[str] = None,
    ) -> str:
        if kind not in ("local", "global", "hierarchical"):
            raise EditError("kind must be local, global or hierarchical.")
        if shape not in _SHAPES:
            raise EditError(f"shape must be one of {', '.join(_SHAPES)}.")
        if direction and direction not in _DIRECTIONS:
            raise EditError("direction must be left, right, up or down.")
        spin = _DIRECTIONS.get(direction, 3)
        if pin:
            symbol, found = self._pin(pin)
            name, point = self._sheet_of(symbol), found.position
            spin = _DIRECTIONS.get(direction) or _OUTWARD.get(found.outward, 3)
        elif x is not None and y is not None:
            name = self._sheet_name(sheet)
            point = _to_point((x, y), {end for wire in self._wires(self._view(name)) for end in wire})
        else:
            raise EditError("Say where: give a pin, or x and y.")
        self._label(name, text, point, kind, spin, shape)
        return f"Add {kind} label {text} at {self._shown(pin) if pin else f'{mm(point[0])}, {mm(point[1])}'}"

    def _label(self, sheet: str, text: str, point: Point, kind: str, spin: int, shape: str) -> None:
        from kipy.geometry import Vector2
        from kipy.schematic_types import GlobalLabel, HierarchicalLabel, LocalLabel

        label = {"local": LocalLabel, "global": GlobalLabel, "hierarchical": HierarchicalLabel}[kind]()
        content = label.text
        content.value = text
        label.text = content
        label.position = Vector2.from_xy(*point)
        label.spin_style = spin
        if kind != "local":
            label.shape = _SHAPES[shape]
        self._view(sheet).create_items(label)

    def _add_no_connect(self, pins: Sequence[str]) -> str:
        from kipy.geometry import Vector2
        from kipy.schematic_types import NoConnectMarker

        if isinstance(pins, str) or not pins:
            raise EditError('pins must be a list, for example ["U1.7"].')
        for name in pins:
            symbol, pin = self._pin(name)
            marker = NoConnectMarker()
            marker.position = Vector2.from_xy(*pin.position)
            self._view(self._sheet_of(symbol)).create_items(marker)
        return f"Mark {', '.join(map(self._shown, pins))} as not connected"

    def _remove(self, references: Sequence[str] = (), ids: Sequence[str] = ()) -> str:
        if isinstance(references, str) or isinstance(ids, str):
            raise EditError("references and ids must be lists.")
        if not references and not ids:
            raise EditError("Give the references of parts to remove, or the ids of other items.")
        for reference in references:
            for symbol in self._find(reference):
                self._view(self._sheet_of(symbol)).remove_items(symbol)
        missing = set(ids)
        for name in self._sheets:
            view = self._view(name)
            items = [item for item in view.get_items() if item.id.value in missing]
            if items:
                view.remove_items(items)
                missing -= {item.id.value for item in items}
        if missing:
            raise EditError(f"There is no item with id {sorted(missing)[0]}.")
        count = f"{len(ids)} item{'s' if len(ids) != 1 else ''}" if ids else ""
        return "Remove " + " and ".join(filter(None, [", ".join(references), count]))


# ----------------------------------------------------------------- helpers


def check_edit(edit: Any, edits: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]]) -> Dict[str, Any]:
    """Return the arguments of *edit*, or say what is wrong with it."""
    if not isinstance(edit, dict):
        raise EditError("Each change must be an object with an action.")
    action = edit.get("action")
    if action not in edits:
        raise EditError(f"There is no action {action!r}. Use one of {', '.join(edits)}.")
    required, optional = edits[action]
    arguments = {k: v for k, v in edit.items() if k != "action" and v is not None}
    if missing := [name for name in required if name not in arguments]:
        raise EditError(f"{', '.join(missing)} is missing.")
    if unknown := [name for name in arguments if name not in required + optional]:
        raise EditError(f"{', '.join(unknown)} is not used here. Allowed: {', '.join(required + optional)}.")
    for name in ("x", "y", "rotation"):
        if name in arguments and (isinstance(arguments[name], bool) or not isinstance(arguments[name], (int, float))):
            raise EditError(f"{name} must be a number.")
    return arguments


def _quarter_turns(rotation: float) -> int:
    if rotation % 90:
        raise EditError("rotation must be 0, 90, 180 or 270.")
    return int(rotation // 90) % 4


def _turned_box(box: Box, turns: int) -> Box:
    return Box.around(turned(p, turns) for p in ((box.left, box.top), (box.right, box.bottom)))


def _routes(a: Pin, b: Pin) -> List[List[Point]]:
    """Return ways to draw a wire from *a* to *b*, level and upright only."""
    stub = 2 * GRID
    starts = [a.position, (a.position[0] + a.outward[0] * stub, a.position[1] + a.outward[1] * stub)]
    stops = [b.position, (b.position[0] + b.outward[0] * stub, b.position[1] + b.outward[1] * stub)]
    routes: List[List[Point]] = []
    for start in starts:
        for stop in stops:
            (ax, ay), (bx, by) = start, stop
            middle_x, middle_y = snap((ax + bx) / 2), snap((ay + by) / 2)
            for corners in (
                [(bx, ay)], [(ax, by)],
                [(middle_x, ay), (middle_x, by)], [(ax, middle_y), (bx, middle_y)],
            ):
                route = _simplified([a.position, start, *corners, stop, b.position])
                if route not in routes:
                    routes.append(route)
    return routes


def _simplified(path: Sequence[Point]) -> List[Point]:
    """Drop the points of *path* that are not corners."""
    kept: List[Point] = []
    for point in path:
        if kept and point == kept[-1]:
            continue
        if len(kept) > 1 and _inside(kept[-1], (kept[-2], point)):
            kept.pop()
        kept.append(point)
    return kept


def _crossings(route: Sequence[Point], boxes: Sequence[Box]) -> int:
    """Return how often *route* runs through one of *boxes*."""
    wires = [Box.around(pair).grown(1) for pair in zip(route, route[1:])]
    return sum(wire.overlaps(box) for wire in wires for box in boxes)


def _inside(point: Point, wire: Tuple[Point, Point]) -> bool:
    """True when *point* is on *wire* but not at one of its ends."""
    (x1, y1), (x2, y2) = wire
    x, y = point
    if point in wire or (x2 - x1) * (y - y1) != (y2 - y1) * (x - x1):
        return False
    return min(x1, x2) <= x <= max(x1, x2) and min(y1, y2) <= y <= max(y1, y2)


def _to_point(value: Any, ends: Iterable[Point]) -> Point:
    """Turn ``[x, y]`` in millimetres into a point that connects.

    KiCad connects only what meets exactly, so a point next to an existing end
    becomes that end, and any other point goes on the grid.
    """
    try:
        x, y = (float(part) * MM for part in value)
    except (TypeError, ValueError):
        raise EditError(f"A point must be [x, y] in millimetres, not {value!r}.") from None
    for end in ends:
        if abs(end[0] - x) < GRID / 4 and abs(end[1] - y) < GRID / 4:
            return end
    return snap(x), snap(y)


def _set_text(symbol: Any, field_name: str, text: str) -> None:
    field = getattr(symbol, field_name)
    content = field.text
    content.value = text
    field.text = content
    setattr(symbol, field_name, field)


def _shift(symbol: Any, field_name: str, dx: int, dy: int) -> None:
    from kipy.geometry import Vector2

    field = getattr(symbol, field_name)
    content = field.text
    content.position = Vector2.from_xy(content.position.x + dx, content.position.y + dy)
    field.text = content
    setattr(symbol, field_name, field)


def _set_mirror(symbol: Any, mirror: str) -> bool:
    if mirror not in ("x", "y", "none"):
        raise EditError("mirror must be x, y or none.")
    transform = symbol.transform
    transform.mirror_x, transform.mirror_y = mirror == "x", mirror == "y"
    symbol.transform = transform
    return True


def _set_fields(
    symbol: Any, *, value: Optional[str], footprint: Optional[str], fields: Optional[Dict[str, str]], dnp: Optional[bool],
) -> bool:
    """Set the given fields and return whether there were any."""
    from kipy.schematic_types import SchematicField

    given = dict(fields or {})
    named = {"value": "value_field", "footprint": "footprint_field", "datasheet": "datasheet_field", "description": "description_field"}
    if value is not None:
        given["Value"] = value
    if footprint is not None:
        given["Footprint"] = footprint
    user = {field.name: field for field in symbol.user_fields}
    for name, text in given.items():
        if name.lower() == "reference":
            raise EditError("Change the reference with new_reference.")
        if name.lower() == "footprint" and text and ":" not in text:
            raise EditError(f"footprint must be LIBRARY:FOOTPRINT, not {text!r}.")
        if name.lower() in named:
            _set_text(symbol, named[name.lower()], str(text))
            continue
        field = user.get(name)
        if field is None:
            field = SchematicField()
            field.name = name
            field.visible = False
            content = field.text
            content.position = symbol.position
            field.text = content
        content = field.text
        content.value = str(text)
        field.text = content
        user[name] = field
    symbol.user_fields = list(user.values())
    if dnp is not None:
        attributes = symbol.attributes
        attributes.do_not_populate = dnp
        symbol.attributes = attributes
    return bool(given) or dnp is not None
