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
from .circuit import reference_key
from .geometry import (
    GRID, MM, Box, Pin, Point, body_box, definition_pins, drawing_box, field_box, item_box, mm, page_frame,
    shown_fields, snap, symbol_box, symbol_pins, text_offsets, turned,
)
from .layout import Arrangement, BlockNet, BlockPart, NoRoom, Shape, TextPlace, arrange, text_choices
from .session import KiCadError
from .values import is_ground, rail_voltage


class EditError(KiCadError):
    """An edit that cannot be made, said so that the model can correct it."""


#: ``action: (required, optional)`` keys.
EDITS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "add_symbol": (("lib_id",), (
        "name", "near", "x", "y", "rotation", "mirror", "unit", "reference", "value", "footprint", "fields", "dnp",
        "sheet",
    )),
    "add_block": (("parts", "connections"), ("near", "x", "y", "sheet")),
    "edit_symbol": (("reference",), ("new_reference", "value", "footprint", "fields", "dnp")),
    "move_symbol": (("reference",), ("x", "y", "rotation", "mirror", "unit")),
    "connect": (("pins",), ("net",)),
    "add_wire": (("points",), ("sheet",)),
    "add_label": (("text",), ("x", "y", "pin", "kind", "shape", "direction", "sheet")),
    "add_no_connect": (("pins",), ()),
    "add_sheet": (("name",), ("file", "near", "x", "y", "width", "height", "sheet")),
    "add_sheet_pins": (("sheet",), ("names", "side")),
    "remove": ((), ("references", "ids")),
}

#: The keys of a part in ``add_block``.
_BLOCK_PART = (("name", "lib_id"), ("value", "footprint", "fields", "dnp", "unit", "rotation", "mirror", "reference"))

_DIRECTIONS = {"left": 1, "up": 2, "right": 3, "down": 4}
_OUTWARD = {(-1, 0): 1, (0, -1): 2, (1, 0): 3, (0, 1): 4}
_SHAPES = {"input": 1, "output": 2, "bidirectional": 3, "tri_state": 4, "passive": 5}
#: Sides of a sheet by their number in KiCad's API, with the way out.
_SIDES = {"left": (1, (-1, 0)), "right": (2, (1, 0)), "top": (3, (0, -1)), "bottom": (4, (0, 1))}
#: A new sheet, and the room between two of its pins.
_SHEET_SIZE, _SHEET_PITCH = (24 * GRID, 16 * GRID), 2 * GRID
#: KiCad's frame and the border of its title block.
_MARGIN = 12 * MM

PinNets = Dict[Tuple[str, str], str]


def _power_types() -> Tuple[int, ...]:
    from kipy.proto.schematic import schematic_types_pb2 as types

    return tuple(
        number for name, number in types.SchematicSymbolType.items() if "POWER" in name
    )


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
        self._read_sheets()
        self._default_sheet = default_sheet if default_sheet in self._sheets else "/"
        self._symbols: Optional[List[Any]] = None
        #: References of new parts, by the name the edits use for them.
        self._names: Dict[str, str] = {}
        #: Sheet and id of parts that were added one by one.
        self._added: List[Tuple[str, str]] = []
        #: Things the user should know that are not errors.
        self.notes: List[str] = []
        self._handlers: Dict[str, Callable[..., str]] = {
            name: getattr(self, f"_{name}") for name in EDITS
        }

    def _read_sheets(self) -> None:
        self._sheets = {sheet.path.path_human_readable or "/": sheet for sheet in self._schematic.iter_sheets()}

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
        self._tidy_texts()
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
        """Resolve ``"U1.5"`` or ``"U1.SDA"``, or the pin of a sheet, ``"Power.VBUS"``."""
        match = re.fullmatch(r"\s*([^.:]+?)[.:](.+?)\s*", str(name))
        if not match:
            raise EditError(f"Write a pin as REFERENCE.PIN, for example \"U1.5\", not {name!r}.")
        if match[1] not in self._names and all(s.reference != match[1] for s in self.symbols):
            if (box := self._sheet_symbol(match[1])) is not None:
                pins = _sheet_pins(box)
                if not pins:
                    raise EditError(f"The sheet {match[1]} has no pins yet. Use add_sheet_pins.")
                return box, pins[_pick_pin(pins, f"The sheet {match[1]}", match[2])]
        units = self._find(match[1])
        pins = [(unit, pin) for unit in units for pin in symbol_pins(unit) if pin.active]
        return pins[_pick_pin([pin for _, pin in pins], match[1], match[2])]

    def _shown(self, name: str) -> str:
        """Return a part or pin with the reference the part got."""
        part, *pin = re.split(r"(?=[.:])", name, maxsplit=1)
        return self._names.get(part, part) + "".join(pin)

    # -------------------------------------------------------------- places

    def _free_place(self, sheet: str, anchor: Any, area: Box) -> Point:
        """Return a place for something of size *area* close to *anchor*."""
        view = self._view(sheet)
        taken = [box for item in view.get_items() if (box := item_box(item)) is not None]
        page = page_frame(view, _MARGIN)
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

    def _free_area(self, sheet: str, area: Box, anchor: Optional[Box]) -> Point:
        """Return how far to move *area* to a free place, close to *anchor* or else at the top left."""
        view = self._view(sheet)
        page = (page_frame(view, _MARGIN) or Box(0, 0, 420 * MM, 297 * MM)).grown(-2 * GRID)
        taken = [box for item in view.get_items() if (box := item_box(item)) is not None]
        # The title block of KiCad's own drawing sheet.
        taken.append(Box(page.right - 108 * MM, page.bottom - 34 * MM, page.right, page.bottom))
        stride, margin = 4 * GRID, 3 * GRID
        width, height = area.right - area.left, area.bottom - area.top
        places = [
            (left, top)
            for top in range(page.top + stride, page.bottom - height, stride)
            for left in range(page.left + stride, page.right - width, stride)
        ]
        if anchor is not None:
            def distance(place: Point) -> Tuple[int, bool, bool]:
                across = max(place[0] - anchor.right, anchor.left - place[0] - width, 0)
                down = max(place[1] - anchor.bottom, anchor.top - place[1] - height, 0)
                level = abs(place[1] - anchor.top)
                return across + 2 * down + level // 2, place[0] < anchor.left, place[1] < anchor.top

            places.sort(key=distance)
        for left, top in places:
            wanted = Box(left, top, left + width, top + height).grown(margin)
            if not any(wanted.overlaps(box) for box in taken):
                return snap((left - area.left) / 2) * 2, snap((top - area.top) / 2) * 2
        raise EditError(
            f"There is no free place of {round(width / MM)} x {round(height / MM)} mm on the sheet {sheet}. "
            "Use another sheet, or ask the user to make room or choose a larger page."
        )

    def _next_reference(self, prefix: str, taken: Iterable[str] = ()) -> str:
        references = [*(s.reference for s in self.symbols), *taken]
        used = {reference_key(r)[1] for r in references if reference_key(r)[0] == prefix}
        number = 1
        while number in used:
            number += 1
        return f"{prefix}{number:02d}" if prefix.startswith("#") else f"{prefix}{number}"

    # --------------------------------------------------------------- edits

    def _library_symbol(self, lib_id: str) -> Any:
        from kipy.errors import KiCadError as KipyError

        if ":" not in str(lib_id):
            raise EditError(f"lib_id must be LIBRARY:SYMBOL, for example \"Device:R\", not {lib_id!r}.")
        try:
            return self._kicad.get_library_symbol(lib_id)
        except KipyError as exc:
            raise EditError(
                f"The library symbol {lib_id!r} was not found. Use library_search to find the right one."
            ) from exc

    def _add_symbol(
        self, lib_id: str, name: str = "", near: str = "", x: Optional[float] = None, y: Optional[float] = None,
        rotation: float = 0, mirror: str = "", unit: int = 1, reference: str = "", value: Optional[str] = None,
        footprint: Optional[str] = None, fields: Optional[Dict[str, str]] = None, dnp: Optional[bool] = None,
        sheet: Optional[str] = None,
    ) -> str:
        definition = self._library_symbol(lib_id)
        anchor = self._find(near)[0] if near else None
        sheet_name = self._sheet_of(anchor) if anchor is not None and sheet is None else self._sheet_name(sheet)
        turns = _quarter_turns(rotation)
        if not 1 <= unit <= max(definition.unit_count, 1):
            raise EditError(f"{lib_id} has {definition.unit_count} units, not a unit {unit}.")

        if x is not None and y is not None:
            position = snap(x * MM), snap(y * MM)
        elif anchor is not None:
            position = self._free_place(sheet_name, anchor, _turned_box(drawing_box(definition, unit), turns))
        elif x is None and y is None:
            position = self._free_area(sheet_name, _turned_box(drawing_box(definition, unit), turns), None)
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
        self._added.append((sheet_name, symbol.id.value))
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

    def _tidy_texts(self) -> None:
        """Move the reference and value of added parts that ended up on top of something."""
        for sheet in dict.fromkeys(name for name, _ in self._added):
            items = {item.id.value: item for item in self._view(sheet).get_items()}
            boxes = {name: _drawn_boxes(item) for name, item in items.items()}
            for symbol in (items[name] for where, name in self._added if where == sheet and name in items):
                name = symbol.id.value
                now = {
                    field: box for field in ("reference_field", "value_field")
                    if (box := field_box(symbol, getattr(symbol, field), height=1.0))
                }
                others = [box for other, drawn in boxes.items() if other != name for box in drawn]
                crowded = any(text.overlaps(box) for text in now.values() for box in others)
                if symbol.reference.startswith("#") or not crowded:
                    continue
                texts = [getattr(symbol, field).text.value for field in now]
                for places in text_choices(symbol_box(symbol), len(texts)):
                    if not any(place.box(text).overlaps(box) for place, text in zip(places, texts) for box in others):
                        for field, place in zip(now, places):
                            _place_text(symbol, field, place)
                        self._update(sheet, [symbol])
                        boxes[name] = _drawn_boxes(symbol)
                        break

    # -------------------------------------------------------------- blocks

    def _add_block(
        self, parts: Sequence[Dict[str, Any]], connections: Sequence[Dict[str, Any]], near: str = "",
        x: Optional[float] = None, y: Optional[float] = None, sheet: Optional[str] = None,
    ) -> str:
        check_block(parts, connections)
        anchor = self._find(near)[0] if near else None
        sheet_name = self._sheet_of(anchor) if anchor is not None and sheet is None else self._sheet_name(sheet)
        members = self._block_parts(parts)
        nets, outside = self._block_nets(members, connections)
        try:
            drawing = arrange([member.shown for member in members], nets)
        except NoRoom as exc:
            raise EditError(f"{exc} Add the parts one by one with add_symbol and connect.") from exc

        if x is not None and y is not None:
            shift = snap((x * MM - drawing.box.left) / 2) * 2, snap((y * MM - drawing.box.top) / 2) * 2
        else:
            shift = self._free_area(sheet_name, drawing.box, item_box(anchor) if anchor is not None else None)
        before = pin_nets(self._schematic)
        self._draw_block(sheet_name, members, nets, drawing, shift)
        self._check_block(members, nets, drawing.names, before)
        for net, pin in outside:
            symbol, found = self._pin(pin)
            reference = getattr(symbol, "reference", "")  # a sheet has none
            if pin_nets(self._schematic).get((reference, found.number), "").rsplit("/", 1)[-1] != net:
                self._name_net(self._sheet_of(symbol), found, net)

        shown = dict.fromkeys(
            member.reference + (f" ({member.part['value']})" if member.part.get("value") else "")
            for member in members if not member.reference.startswith("#")
        )
        where = f" near {self._shown(near)}" if near else ""
        return f"Add {', '.join(shown) or 'symbols'}, connected as a block{where}" + (
            f" on {sheet_name}" if sheet_name != "/" else ""
        )

    def _block_parts(self, parts: Sequence[Dict[str, Any]]) -> List["_Member"]:
        """Look up the parts of a block and give them references."""
        power, members, references = _power_types(), [], {}
        for part in parts:
            name, unit = str(part["name"]), part.get("unit", 1)
            definition = self._library_symbol(part["lib_id"])
            if not 1 <= unit <= max(definition.unit_count, 1):
                raise EditError(f"{part['lib_id']} has {definition.unit_count} units, not a unit {unit}.")
            reference = references.get(name) or part.get("reference")
            if not reference:
                prefix = definition.reference_field.text.value.rstrip("?") or "U"
                reference = self._next_reference(prefix, [m.reference for m in members])
            elif name not in references and any(s.reference == reference for s in self.symbols):
                raise EditError(f"{reference} is already used. Leave reference out to get the next free one.")
            references[name] = reference
            members.append(_Member(name, unit, reference, part, definition, definition.type in power))
        return members

    def _block_nets(
        self, members: List["_Member"], connections: Sequence[Dict[str, Any]],
    ) -> Tuple[List[BlockNet], List[Tuple[str, str]]]:
        """Return the nets of a block, and the pins outside of it with the net they get.

        Adds a unit of a part to *members* when a pin on it is used.
        """
        groups: List[Tuple[str, set]] = []
        outside: List[Tuple[str, str]] = []
        for connection in connections:
            net, pins = str(connection.get("net", "")).rsplit("/", 1)[-1], set()
            for name in connection["pins"]:
                part, _, pin = str(name).partition(".")
                own = [member for member in members if member.name == part]
                if own:
                    pins.add(self._block_pin(members, own, pin))
                else:
                    self._pin(name)  # says what is wrong with it
                    outside.append((net, name))
            for other in [g for g in groups if g[1] & pins or net and g[0] == net]:
                if net and other[0] and other[0] != net:
                    raise EditError(f"{other[0]} and {net} are connected to the same pin.")
                groups.remove(other)
                net, pins = net or other[0], pins | other[1]
            groups.append((net, pins))
        return [self._block_net(net, sorted(pins)) for net, pins in groups if pins], outside

    def _block_pin(self, members: List["_Member"], own: List["_Member"], wanted: str) -> Tuple[str, str]:
        first = own[0]
        pins = definition_pins(first.definition)
        number = pins[_pick_pin(pins, first.name, wanted)].number
        for member in own:
            if any(pin.number == number for pin in member.shape.pins):
                return member.key, number
        for unit in range(1, first.definition.unit_count + 1):
            member = _Member(first.name, unit, first.reference, first.part, first.definition, first.is_power)
            if any(pin.number == number for pin in member.shape.pins):
                members.insert(members.index(own[-1]) + 1, member)
                return member.key, number
        raise EditError(f"{first.name} has no pin {wanted!r}.")

    def _block_net(self, name: str, pins: List[Tuple[str, str]]) -> BlockNet:
        if not name:
            return BlockNet(pins=pins)
        lib_id = self._power_symbol(name)
        volts = rail_voltage(name)
        below = is_ground(name) or volts is not None and volts < 0
        kind = "ground" if below else "supply" if lib_id or volts else "signal"
        net = BlockNet(name, kind, pins, label=self._label_kind(name))
        if lib_id:
            definition = self._kicad.get_library_symbol(lib_id)
            text = definition.value_field.text
            shown = text_offsets(text, name, 1.3).moved(text.position.x, text.position.y)
            net.symbol = drawing_box(definition).joined(shown)
        return net

    def _draw_block(
        self, sheet: str, members: List["_Member"], nets: List[BlockNet], drawing: Arrangement, shift: Point,
    ) -> None:
        dx, dy = shift
        for member in members:
            place, part = drawing.places[member.key], member.part
            position = place.x + dx, place.y + dy
            symbol = self._place(sheet, part["lib_id"], position, place.turns, member.unit, member.reference)
            if place.mirror:
                _set_mirror(symbol, place.mirror)
            _set_fields(
                symbol, value=part.get("value"), footprint=part.get("footprint"), fields=part.get("fields"),
                dnp=part.get("dnp"),
            )
            for field, text in zip(member.text_fields, place.texts):
                _place_text(symbol, field, text.moved(dx, dy))
            self._update(sheet, [symbol])
            self._names[member.name] = member.reference
        ends = []
        for net, (px, py), turns in drawing.symbols:
            ends.append((px + dx, py + dy))
            self._place(sheet, self._power_symbol(nets[net].name), ends[-1], turns, 1, self._next_reference("#PWR"))
        self._add_wires(sheet, [((ax + dx, ay + dy), (bx + dx, by + dy)) for (ax, ay), (bx, by), _ in drawing.wires])
        self._join_wires(sheet, ends)
        for net, (px, py), spin in drawing.labels:
            self._label(sheet, drawing.names[net], (px + dx, py + dy), nets[net].label, spin, "passive")

    def _check_block(self, members: List["_Member"], nets: List[BlockNet], names: List[str], before: PinNets) -> None:
        """Make sure that a block is connected as asked, and to nothing else."""
        after = pin_nets(self._schematic)
        references = {member.key: member.reference for member in members}
        used: Dict[str, int] = {}
        for number, net in enumerate(nets):
            found = {after.get((references[key], pin), "") for key, pin in net.pins}
            if len(found) != 1 or used.setdefault(next(iter(found)), number) != number:
                pins = ", ".join(f"{references[key]}.{pin}" for key, pin in net.pins)
                raise EditError(
                    f"The block does not fit here: {names[number] or 'the net'} with the pins {pins} touches something "
                    "else, or is not joined. Leave x and y out, or add the parts with add_symbol and connect."
                )
        if joined := joined_nets(before, after):
            raise EditError(f"The block would join {' and '.join(joined[0])}. Leave x and y out to use a free place.")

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
        if boxes := [name for name, (symbol, _) in zip(pins, found) if type(symbol).__name__ == "SheetSymbol"]:
            raise EditError(f"{boxes[0]} is the pin of a sheet. Give a net to connect it.")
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
        self._label(sheet, local, pin.position, self._label_kind(net), _OUTWARD.get(pin.outward, 3), "passive")

    def _label_kind(self, net: str) -> str:
        """Return the kind of label that the design uses for *net*."""
        is_global = any(
            label.text.value == net and type(label).__name__ == "GlobalLabel"
            for name in self._sheets for label in self._view(name).get_labels()
        )
        return "global" if is_global else "local"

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
            if self._pin_key(pin)[0].startswith("#"):
                # ERC does not see a symbol right on a PWR_FLAG as connected.
                end = (end[0], end[1] + pin.outward[1] * 2 * GRID)
                self._add_wires(sheet, [(pin.position, end)])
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
        # KiCad makes one wire of two that lie on each other, and a trial could not be taken back.
        wires_there = self._wires(view)
        free = [route for route in _routes(a, b) if not _runs_along(route, wires_there)]
        routes = sorted(free, key=lambda route: (_crossings(route, parts), len(route)))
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
        # ERC names the pin of a power symbol, and nobody sees the reference of one.
        owners = {
            pin.id: symbol.id.value
            for symbol in self.symbols if symbol.reference.startswith("#") for pin in symbol_pins(symbol)
        }
        ids = list(dict.fromkeys(owners.get(item, item) for item in ids))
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


    # -------------------------------------------------------------- sheets

    def _sheet_symbol(self, name: str) -> Optional[Any]:
        """Return the box that stands for a sheet, by the name on it or the whole path."""
        found = [
            box for parent in self._sheets for box in self._view(parent).get_sheet_symbols()
            if name.strip("/") in (box.name_field.text.value, f"{parent}{box.name_field.text.value}".strip("/"))
        ]
        if len(found) > 1:
            raise EditError(f"There are several sheets named {name}. Write the whole path, for example \"/Power/{name}\".")
        return found[0] if found else None

    def _add_sheet(
        self, name: str, file: str = "", near: str = "", x: Optional[float] = None, y: Optional[float] = None,
        width: Optional[float] = None, height: Optional[float] = None, sheet: Optional[str] = None,
    ) -> str:
        from kipy.geometry import Vector2
        from kipy.schematic_types import SheetSymbol

        name = str(name).strip()
        if not name or re.search(r"[/\\.:\"{}\n]", name):
            raise EditError("A sheet needs a name without / . : and quotes.")
        anchor = self._find(near)[0] if near else None
        parent = self._sheet_of(anchor) if anchor is not None and sheet is None else self._sheet_name(sheet)
        if f"{parent}{name}/" in self._sheets:
            raise EditError(f"There is already a sheet {parent}{name}/.")
        if [one.filename for one in self._sheets.values()].count(self._sheets[parent].filename) > 1:
            raise EditError(f"The sheet {parent} is used more than once, so a new one would be in each of them. Add it in KiCad.")
        file = str(file).strip() or re.sub(r"[^\w-]+", "_", name).strip("_").lower() + ".kicad_sch"
        if not re.fullmatch(r"[\w][\w .+-]*\.kicad_sch", file):
            raise EditError("file must be a plain name that ends in .kicad_sch. It goes into the folder of the project.")
        if any(one.filename.casefold() == file.casefold() for one in self._sheets.values()):
            raise EditError(f"{file} is a sheet of this design already. Give another file.")

        size = [
            _SHEET_SIZE[number] if given is None else max(snap(given * MM), 4 * GRID)
            for number, given in enumerate((width, height))
        ]
        if x is not None and y is not None:
            left, top = snap(x * MM), snap(y * MM)
        else:
            # The name is above, the file below.
            area = Box(0, -2 * GRID, size[0], size[1] + 2 * GRID)
            left, top = self._free_area(parent, area, item_box(anchor) if anchor is not None else None)
        box = SheetSymbol()
        box.position, box.size = Vector2.from_xy(left, top), Vector2.from_xy(*size)
        box.border_stroke.width = round(0.1524 * MM)
        for field, value in (("name_field", name), ("filename_field", file)):
            shown = getattr(box, field)
            text = shown.text
            text.value = value
            shown.text = text
            setattr(box, field, shown)
        _place_sheet_texts(box)
        self._view(parent).create_items(box)
        self._read_sheets()
        where = f"near {self._shown(near)}" if anchor is not None and x is None else f"at {mm(left)}, {mm(top)}"
        return f"Add the sheet {parent}{name}/ with the file {file} {where}"

    def _add_sheet_pins(self, sheet: str, names: Optional[Sequence[str]] = None, side: str = "") -> str:
        from kipy.geometry import Vector2
        from kipy.schematic_types import SheetPin

        if side and side not in ("left", "right"):
            raise EditError("side must be left or right.")
        inside = self._sheet_name(sheet)
        box = self._sheet_symbol(inside)
        if box is None:
            raise EditError(f"{inside} is the first sheet, which has no pins. Name one below it.")
        shapes = {
            label.text.value: label.shape for label in self._view(inside).get_labels() if type(label).__name__ == "HierarchicalLabel"
        }
        there = {pin.text.value for pin in box.pins}
        if isinstance(names, str):
            names = [names]
        wanted = list(dict.fromkeys(names)) if names else sorted(set(shapes) - there)
        if missing := [name for name in wanted if name not in shapes]:
            raise EditError(
                f"There is no hierarchical label {missing[0]!r} on {inside}. There are {', '.join(sorted(shapes)) or 'none'}. "
                "Add it there first, with add_label and kind hierarchical."
            )
        wanted = [name for name in wanted if name not in there]
        if not wanted:
            raise EditError(f"Every hierarchical label on {inside} has its pin already.")
        left, top = box.position.x, box.position.y
        lowest = {name: max([top, *(pin.position.y for pin in box.pins if pin.side == number)]) for name, (number, _) in _SIDES.items()}
        made = []
        for name in wanted:
            # Signals come in at the left and go out at the right.
            at = side or ("right" if shapes[name] == _SHAPES["output"] else "left")
            lowest[at] += _SHEET_PITCH
            pin = SheetPin()
            text = pin.text
            text.value = name
            pin.text = text
            pin.shape, pin.side = shapes[name], _SIDES[at][0]
            pin.spin_style = _DIRECTIONS["right" if at == "left" else "left"]  # the text goes inwards
            pin.position = Vector2.from_xy(left + (box.size.x if at == "right" else 0), lowest[at])
            made.append(pin)
        box.pins = [*box.pins, *made]
        if (needed := max(lowest["left"], lowest["right"]) + _SHEET_PITCH - top) > box.size.y:
            box.size = Vector2.from_xy(box.size.x, needed)
            _place_sheet_texts(box)
        self._view(self._sheet_of(box)).update_items(box)
        return f"Add {'pins' if len(wanted) > 1 else 'the pin'} {', '.join(wanted)} to the sheet {inside}"


# ----------------------------------------------------------------- helpers


def _place_sheet_texts(box: Any) -> None:
    """Put the name of a sheet above it and its file below, as KiCad does."""
    from kipy.geometry import Vector2

    gap = MM * 3 // 5
    for name, y, align in (("name_field", box.position.y - gap, 3), ("filename_field", box.position.y + box.size.y + gap, 1)):
        field = getattr(box, name)
        text = field.text
        attributes = text.attributes
        attributes.horizontal_alignment, attributes.vertical_alignment = 1, align
        attributes.size = Vector2.from_xy(GRID, GRID)
        text.attributes = attributes
        text.position = Vector2.from_xy(box.position.x, y)
        field.text, field.visible = text, True
        setattr(box, name, field)


def _sheet_pins(box: Any) -> List[Pin]:
    ways = dict(_SIDES.values())
    return [
        Pin(pin.text.value, pin.text.value, (pin.position.x, pin.position.y), ways.get(pin.side, (-1, 0)), pin.id.value)
        for pin in box.pins
    ]


class _Member:
    """A part of a block, or one unit of it."""

    def __init__(
        self, name: str, unit: int, reference: str, part: Dict[str, Any], definition: Any, is_power: bool,
    ) -> None:
        self.name, self.unit, self.reference = name, unit, reference
        self.part, self.definition, self.is_power = part, definition, is_power
        self.key = f"{name}/{unit}"
        texts: Tuple[str, ...] = ()
        #: The fields that get a new place, in the order of the texts.
        self.text_fields: Tuple[str, ...] = ()
        if is_power:  # PWR_FLAG and the like keep their text where the library has it
            text = definition.value_field.text
            written = text_offsets(text, text.value, 1.3).moved(text.position.x, text.position.y)
            body = drawing_box(definition, unit).joined(written)
        else:
            body = body_box(definition, unit)
            letter = chr(ord("A") + unit - 1) if definition.unit_count > 1 else ""
            value = str(part.get("value", definition.value_field.text.value))
            shown = [
                (field, text) for field, text in (("reference_field", reference + letter), ("value_field", value))
                if getattr(definition, field).visible and text
            ]
            self.text_fields = tuple(field for field, _ in shown)
            texts = tuple(text for _, text in shown)
        self.shape = Shape(tuple(definition_pins(definition, unit)), body, definition.show_pin_numbers and not is_power)
        rotation = part.get("rotation")
        if (rotation or part.get("mirror")) and len({pin.position for pin in self.shape.pins}) < 3:
            raise EditError(f"KiAssist turns parts with two pins itself. Leave rotation and mirror out for {name}.")
        if part.get("mirror") not in (None, "x", "y", "none"):
            raise EditError("mirror must be x, y or none.")
        self.shown = BlockPart(
            self.key, self.shape, reference_key(reference)[0], texts,
            None if rotation is None else _quarter_turns(rotation), (part.get("mirror") or "").replace("none", ""),
        )


def _drawn_boxes(item: Any) -> List[Box]:
    """Return the areas an item covers, a symbol apart from its texts."""
    if type(item).__name__ == "SchematicSymbolInstance":
        texts = (field_box(item, field, height=1.0) for field in shown_fields(item))
        return [symbol_box(item), *(box for box in texts if box)]
    box = item_box(item)
    return [box.grown(1)] if box else []


def _pick_pin(pins: Sequence[Pin], part: str, wanted: str) -> int:
    """Return the index of the pin with this number, or else with this name."""
    for key in (lambda p: p.number, lambda p: p.name):
        found = [index for index, pin in enumerate(pins) if key(pin) == wanted]
        if len({pins[index].position for index in found}) == 1:
            return found[0]
        if found:
            numbers = ", ".join(pins[index].number for index in found)
            raise EditError(f"{part} has several pins named {wanted}. Use the number: {numbers}.")
    listing = ", ".join(f"{p.number} ({p.name})" if p.name and p.name != "~" else p.number for p in pins[:80])
    raise EditError(f"{part} has no pin {wanted!r} on a placed unit. Its pins are {listing}.")


def _check_keys(entry: Any, required: Tuple[str, ...], optional: Tuple[str, ...]) -> None:
    if not isinstance(entry, dict):
        raise EditError(f"{entry!r} must be an object with {', '.join(required)}.")
    if missing := [name for name in required if entry.get(name) is None]:
        raise EditError(f"{', '.join(missing)} is missing.")
    if unknown := [name for name in entry if name not in required + optional]:
        raise EditError(f"{', '.join(unknown)} is not used here. Allowed: {', '.join(required + optional)}.")


def _place_text(symbol: Any, field_name: str, place: TextPlace) -> None:
    """Put a field where *place* says, level however the symbol is turned."""
    from kipy.geometry import Vector2

    transform = symbol.transform
    turns = max(transform.orientation - 1, 0), transform.mirror_x, transform.mirror_y
    angle = 90 if turns[0] % 2 else 0
    # The way the text runs from its anchor when it is aligned left.
    runs_right = turned(turned((1, 0), angle // 90), *turns) == (1, 0)
    align = {"left": 1, "center": 2, "right": 3}[place.align]
    field = getattr(symbol, field_name)
    text = field.text
    attributes = text.attributes
    attributes.angle = angle
    attributes.horizontal_alignment = align if runs_right else 4 - align
    attributes.vertical_alignment = 2
    text.attributes = attributes
    text.position = Vector2.from_xy(place.x, place.y)
    field.text = text
    setattr(symbol, field_name, field)


def check_edit(edit: Any, edits: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]]) -> Dict[str, Any]:
    """Return the arguments of *edit*, or say what is wrong with it."""
    if not isinstance(edit, dict):
        raise EditError("Each change must be an object with an action.")
    action = edit.get("action")
    if action not in edits:
        raise EditError(f"There is no action {action!r}. Use one of {', '.join(edits)}.")
    arguments = {k: v for k, v in edit.items() if k != "action" and v is not None}
    _check_keys(arguments, *edits[action])
    for name in ("x", "y", "rotation"):
        if name in arguments and (isinstance(arguments[name], bool) or not isinstance(arguments[name], (int, float))):
            raise EditError(f"{name} must be a number.")
    return arguments


def check_block(parts: Any, connections: Any) -> None:
    """Say what is wrong with the parts and connections of a block, as far as that shows without KiCad."""
    if not isinstance(parts, (list, tuple)) or not parts:
        raise EditError('parts must be a list, for example [{"name": "r", "lib_id": "Device:R", "value": "10k"}].')
    units: List[Tuple[str, int]] = []
    for number, part in enumerate(parts, start=1):
        try:
            _check_keys(part, *_BLOCK_PART)
        except EditError as exc:
            raise EditError(f"Part {number}: {exc}") from None
        units.append((str(part["name"]), part.get("unit", 1)))
        if units.count(units[-1]) > 1:
            raise EditError(f"Two parts have the name {part['name']!r}.")
    names = [name for name, _ in units]

    if not isinstance(connections, (list, tuple)) or not connections:
        raise EditError(
            'connections must be a list, for example [{"net": "GND", "pins": ["c.2"]}, {"pins": ["r.1", "d.A"]}].'
        )
    for connection in connections:
        _check_keys(connection, ("pins",), ("net",))
        if not isinstance(connection["pins"], (list, tuple)):
            raise EditError('pins must be a list, for example ["r.1", "c.1"].')
        for pin in connection["pins"]:
            part, dot, _ = str(pin).partition(".")
            if not dot:
                raise EditError(f"Write a pin as NAME.PIN, for example \"r.1\", not {pin!r}.")
            if part not in names and not connection.get("net"):
                raise EditError(
                    f"There is no part {part!r} in this block. Give the connection a net to reach other parts."
                )


def _quarter_turns(rotation: float) -> int:
    if rotation % 90:
        raise EditError("rotation must be 0, 90, 180 or 270.")
    return int(rotation // 90) % 4


def _turned_box(box: Box, turns: int) -> Box:
    return Box.around(turned(p, turns) for p in ((box.left, box.top), (box.right, box.bottom)))


def _runs_along(route: Sequence[Point], wires: Sequence[Tuple[Point, Point]]) -> bool:
    """True when a part of *route* lies on a wire."""
    for start, end in zip(route, route[1:]):
        for other, stop in wires:
            for along in (0, 1):
                across = 1 - along
                if start[across] == end[across] == other[across] == stop[across] and (
                    min(max(start[along], end[along]), max(other[along], stop[along]))
                    > max(min(start[along], end[along]), min(other[along], stop[along]))
                ):
                    return True
    return False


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
