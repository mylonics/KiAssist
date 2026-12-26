"""The edits a model can ask for on a schematic.

Each edit is a small dictionary such as
``{"action": "connect", "pins": ["C12.1"], "net": "+3V3"}``.  They are made
one after the other on a copy of the design, so an edit can use what an
earlier one added.  Positions are in millimetres, as KiCad shows them.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Callable, Collection, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from ..cancellation import Cancelled, is_cancelled
from .changeset import sheet_key
from .circuit import has_number, reference_key, told_apart
from .design_setup import TITLE_OF_SHEET, set_titles
from .geometry import (
    GRID, MM, Box, Pin, Point, body_box, definition_pins, drawing_box, field_box, item_box, label_box, mm, page_frame,
    shown_fields, snap, symbol_box, symbol_outline, symbol_pins, text_offsets, text_width,
)
from .layout import Arrangement, BlockNet, BlockPart, NoRoom, Shape, arrange, beside, text_choices
from .remembered import Remembered
from .rewire import Nets, Rewiring, joined_nets, nets_of_symbols, pin_nets, short
from .symbol_items import (
    SHAPES, EditError, PinKey, PinNets, pick_pin, place_text, power_types, quarter_turns, set_fields, set_mirror, set_text,
    turned_box,
)
from .values import is_ground, rail_voltage
from .wiring import on_wire

#: ``action: (required, optional)`` keys.
EDITS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "add_symbol": (("lib_id",), (
        "name", "near", "x", "y", "rotation", "mirror", "unit", "reference", "value", "footprint", "fields", "dnp",
        "sheet",
    )),
    "add_block": (("parts", "connections"), ("near", "x", "y", "sheet")),
    "edit_symbol": ((), ("reference", "references", "new_reference", "value", "footprint", "fields", "dnp")),
    "renumber": ((), ("references", "prefix", "start", "by", "sheet")),
    "move_symbol": (("reference",), ("x", "y", "rotation", "mirror", "unit")),
    "replace_symbol": (("reference", "lib_id"), ("value", "footprint", "fields", "pins")),
    "move_to_sheet": (("references", "sheet"), ()),
    "connect": (("pins",), ("net",)),
    "disconnect": (("pins",), ()),
    "rename_net": (("net", "to"), ()),
    "add_wire": (("points",), ("sheet",)),
    "add_label": (("text",), ("x", "y", "pin", "kind", "shape", "direction", "sheet")),
    "add_no_connect": (("pins",), ()),
    "add_text": (("text",), ("x", "y", "near", "size", "sheet")),
    "add_sheet": (("name",), ("file", "near", "x", "y", "width", "height", "sheet")),
    "add_sheet_pins": (("sheet",), ("names", "side")),
    "remove": ((), ("references", "ids")),
    **TITLE_OF_SHEET,
}

#: The keys of a part in ``add_block``.
_BLOCK_PART = (("name", "lib_id"), ("value", "footprint", "fields", "dnp", "unit", "rotation", "mirror", "reference"))

_DIRECTIONS = {"left": 1, "up": 2, "right": 3, "down": 4}
_OUTWARD = {(-1, 0): 1, (0, -1): 2, (1, 0): 3, (0, 1): 4}
#: Sides of a sheet by their number in KiCad's API, with the way out.
_SIDES = {"left": (1, (-1, 0)), "right": (2, (1, 0)), "top": (3, (0, -1)), "bottom": (4, (0, 1))}
#: A new sheet, and the room between two of its pins.
_SHEET_SIZE, _SHEET_PITCH = (24 * GRID, 16 * GRID), 2 * GRID
#: How much farther away a part may be where its texts have room, in steps of the search.
_WORTH_FOR_TEXTS = 8
#: KiCad's numbers for inputs and supply inputs, which do not work without a net.
_NEEDS_A_NET = {1, 8}
#: Edits that change a drawing, and with it each use of its sheet.
_FOR_EVERY_USE = {
    "add_no_connect", "connect", "disconnect", "edit_symbol", "move_symbol", "remove", "replace_symbol",
}
#: KiCad's frame and the border of its title block.
_MARGIN = 12 * MM


class SchematicEditor(Rewiring):
    """Makes edits on the copy of a schematic that is open without a window."""

    def __init__(self, kicad: Any, schematic: Any, default_sheet: str = "/") -> None:
        self._kicad = kicad
        self._schematic = Remembered(schematic)
        self._read_sheets()
        self._default_sheet = default_sheet if default_sheet in self._sheets else "/"
        self._symbols: Optional[List[Any]] = None
        #: What was worked out from the symbols as they are, until one of them changes.
        self._worked_out: Tuple[Optional[List[Any]], Dict[str, Any]] = (None, {})
        #: What was connected before the first edit, as an edit can take the name of a net away that a later one uses.
        self._first: Optional[Nets] = None
        #: The references that new parts have where their sheet is used again, by their own one and that sheet.
        self._elsewhere: Dict[Tuple[str, str], str] = {}
        #: Pins that were taken off their nets.
        self._taken_off: Set[PinKey] = set()
        #: References of new parts, by the name the edits use for them.
        self._names: Dict[str, str] = {}
        #: The units that were added under a name of their own.
        self._units: Dict[str, int] = {}
        #: Sheet and id of parts that were added one by one, or moved.
        self._added: List[Tuple[str, str]] = []
        #: The ids of parts that were turned or mirrored.
        self._turned: Set[str] = set()
        #: New parts by what was asked for, and then by the sheet that it was asked for.  See :meth:`_there_already`.
        self._asked: Dict[Tuple[Any, ...], Dict[str, List[str]]] = {}
        #: References of parts that were removed because their drawing was, on another use of their sheet.
        self._gone_along: Set[str] = set()
        #: Things the user should know that are not errors.
        self.notes: List[str] = []
        #: The same, where another draft would not do better.
        self.asides: List[str] = []
        #: Names that KiAssist gave to nets which had none.
        self.own_names: List[str] = []
        #: References that parts of the design have now, by the ones they had.
        self.renamed: Dict[str, str] = {}
        #: The nets at the start, by the sheet and id of a symbol, its reference and the number of the pin.
        self._at_start: Dict[Tuple[str, str, str, str], str] = {}
        #: Names for the symbols of parts that share their reference with another, by sheet and id.
        self._told_apart: Dict[Tuple[str, str], str] = {}
        self._exchanged: List[Tuple[Set[str], Dict[PinKey, PinKey]]] = []
        #: The room inside the frame, by the names of sheets.
        self._pages: Dict[str, Box] = {}
        #: Symbols of the libraries, by library and name.
        self._library: Dict[str, Any] = {}
        #: Nets that have no symbol in KiCad's library for supplies.
        self._no_supplies: Set[str] = set()
        self._handlers: Dict[str, Callable[..., str]] = {
            name: getattr(self, f"_{name}") for name in EDITS
        }

    def _read_sheets(self) -> None:
        self._sheets = {sheet.path.path_human_readable or "/": sheet for sheet in self._schematic.iter_sheets()}

    # ------------------------------------------------------------- running

    def run(self, edits: Sequence[Dict[str, Any]]) -> List[str]:
        """Make *edits* in order and return a sentence for each."""
        done = []
        if any(isinstance(edit, dict) and edit.get("action") == "renumber" for edit in edits):
            self._at_start = nets_of_symbols(self._schematic)
        if any(isinstance(edit, dict) and (edit.get("net") or edit.get("connections")) for edit in edits):
            self._first = self._nets()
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
            along = self._change_along(edit["action"], arguments)
            return self._handlers[edit["action"]](**arguments) + along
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

    def _from_symbols(self, name: str, work: Callable[[], Any]) -> Any:
        """Return what *work* makes of the symbols, and do that once for as long as they stay the same."""
        symbols = self.symbols
        if self._worked_out[0] is not symbols:
            self._worked_out = symbols, {}
        kept = self._worked_out[1]
        if name not in kept:
            kept[name] = work()
        return kept[name]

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
        found = self._called(reference)
        # On a sheet that is used twice, the same symbol is there twice.
        drawn = {s.id.value: s.unit for s in found}
        if not reference.startswith("#") and (parts := max(Counter(drawn.values()).values())) > 1:
            raise EditError(
                f"{parts} parts have the reference {reference}. Give each a number of its own first, with renumber and "
                "\"by\": \"missing\"."
            )
        return found

    def _called(self, reference: str) -> List[Any]:
        """Return all symbols with a reference, also those of several parts that share it."""
        reference = self._names.get(reference, reference)
        # KiCad has them in no order, and the first one is what a new part goes beside.
        found = sorted((s for s in self.symbols if s.reference == reference), key=lambda s: s.unit)
        if not found:
            prefix = reference_key(reference)[0]
            close = sorted({s.reference for s in self.symbols if reference_key(s.reference)[0] == prefix}, key=reference_key)
            hint = f" Parts with that prefix: {', '.join(close[:30])}." if close else ""
            raise EditError(f"There is no part {reference!r}.{hint}")
        return found

    # ------------------------------------------ sheets used more than once

    def _uses(self) -> Dict[str, List[Any]]:
        """Return the symbols on sheets that are used more than once, by their id: there is one for each use."""
        def found() -> Dict[str, List[Any]]:
            uses: Dict[str, List[Any]] = {}
            for symbol in self.symbols:
                uses.setdefault(symbol.id.value, []).append(symbol)
            return {name: symbols for name, symbols in uses.items() if len(symbols) > 1}

        files = [sheet.filename for sheet in self._sheets.values()]
        return self._from_symbols("uses", found) if len(set(files)) < len(files) else {}

    def _with_uses(self, pins: Iterable[PinKey]) -> Set[PinKey]:
        """Return *pins*, and the same ones where their sheet is used again.  What an edit does to the one happens to the others."""
        given = set(pins)
        every = set(given)
        for symbols in self._uses().values():
            references = {symbol.reference for symbol in symbols}
            every |= {(other, number) for reference, number in given if reference in references for other in references}
        return every

    def _change_along(self, action: str, arguments: Mapping[str, Any]) -> str:
        """Say which other parts an edit changes too, as they are the same drawing."""
        if action not in _FOR_EVERY_USE or not (uses := self._uses()) or not arguments.keys() - {"reference", "new_reference"}:
            return ""
        given = [arguments.get("reference") or "", *arguments.get("references", ()), *arguments.get("pins", ())]
        named = {self._shown(str(name)).partition(".")[0].partition(":")[0] for name in given}
        others = {
            symbol.reference: self._sheet_of(symbol) for symbols in uses.values() if any(s.reference in named for s in symbols)
            for symbol in symbols if symbol.reference not in named and not symbol.reference.startswith("#")
        }
        if not others:
            return ""
        return f", and with it {', '.join(sorted(others, key=reference_key))} on {' and '.join(sorted(set(others.values())))}, which is the same drawing"

    def _number_uses(self, sheet: str, symbol: Any) -> None:
        """Give the new part *symbol* a reference of its own wherever its *sheet* is used again."""
        for other, where in self._sheets.items():
            if other == sheet or where.filename != self._sheets[sheet].filename:
                continue
            if (reference := self._elsewhere.get((symbol.reference, other))) is None:
                # Another unit of the part may be there already.
                units = {unit.id.value for unit in self.symbols if unit.reference == symbol.reference} - {symbol.id.value}
                reference = next((
                    use.reference for unit in units for use in self._uses().get(unit, ()) if self._sheet_of(use) == other
                ), None) or self._next_reference(_kind(symbol.reference))
                self._elsewhere[symbol.reference, other] = reference
            # KiCad knows nothing of the part there before somebody tells it the reference.
            use = type(symbol)(symbol.proto)
            use.path = where.path
            set_text(use, "reference_field", reference)
            self._update(other, [use])

    def _there_already(self, asked: Tuple[Any, ...], sheet: str) -> Tuple[str, str]:
        """Return what a part is called that is on *sheet* since it was *asked* for on another use of it, and the other one."""
        done = self._asked.get(asked, {})
        here = len(done.get(sheet, ()))
        for other, references in done.items():
            if other != sheet and here < len(references) and (found := self._elsewhere.get((references[here], sheet))):
                return found, references[here]
        return "", ""

    def _said_elsewhere(self, references: Iterable[str]) -> str:
        """Say what new parts are called where their sheet is used again."""
        wanted = set(references)
        said: Dict[str, List[str]] = {}
        for (reference, sheet), other in self._elsewhere.items():
            if reference in wanted and not reference.startswith("#"):
                said.setdefault(sheet, []).append(other)
        return "".join(f", and with it {', '.join(names)} on {sheet}, which is the same drawing" for sheet, names in said.items())

    def _unit(self, name: str, first: bool = False) -> Any:
        """Return the unit called ``"U1B"``, or any one of ``"U1"``, the *first* if that matters."""
        if (match := re.fullmatch(r"([A-Za-z]+\d+)([A-Z])", str(name))) and all(s.reference != name for s in self.symbols):
            if found := [s for s in self.symbols if s.reference == match[1] and s.unit == ord(match[2]) - ord("A") + 1]:
                return found[0]
        found = self._find(name)
        return min(found, key=lambda symbol: symbol.unit) if first else found[0]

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
                return box, pins[pick_pin(pins, f"The sheet {match[1]}", match[2], by_function=False)]
        units, meant = self._find(match[1]), self._units.get(match[1])
        pins = [(unit, pin) for unit in units for pin in symbol_pins(unit) if pin.active]
        # Each amplifier in a package has a pin called "+".
        own = [(unit, pin) for unit, pin in pins if unit.unit == meant and match[2] in (pin.number, pin.name)]
        pins = own or pins
        return pins[pick_pin([pin for _, pin in pins], match[1], match[2])]

    def _shown(self, name: str) -> str:
        """Return a part or pin with the reference the part got."""
        part, *pin = re.split(r"(?=[.:])", name, maxsplit=1)
        return self._names.get(part, part) + "".join(pin)

    # -------------------------------------------------------------- places

    def _free_place(self, sheet: str, anchor: Any, area: Box, texts: Sequence[str] = ()) -> Point:
        """Return a place for something of size *area* close to *anchor*, with room for *texts* beside it where there is some."""
        view = self._view(sheet)
        taken = [box for item in view.get_items() if (box := item_box(item)) is not None]
        page = self._page(sheet)
        start = (snap(anchor.position.x), snap(anchor.position.y))
        steps = [
            (dx, dy) for dx in range(-30, 31) for dy in range(-30, 31) if dx or dy
        ]
        # Beside the part reads better than above or below it.
        steps.sort(key=lambda s: (s[0] ** 2 + 2 * s[1] ** 2, s[0] < 0, s[1] < 0))
        written = area
        for place, text in zip(beside(area, len(texts)), texts):
            written = written.joined(place.box(text))
        narrow: Optional[Point] = None
        far = math.inf
        for dx, dy in steps:
            if math.hypot(dx, dy) > far:
                break
            x, y = start[0] + dx * 2 * GRID, start[1] + dy * 2 * GRID
            wanted = area.moved(x, y).grown(2 * GRID)
            if not page.contains(wanted) or any(wanted.overlaps(box) for box in taken):
                continue
            with_texts = written.moved(x, y)
            if page.contains(with_texts) and not any(with_texts.overlaps(box) for box in taken):
                return x, y
            if narrow is None:
                narrow, far = (x, y), math.hypot(dx, dy) + _WORTH_FOR_TEXTS
        if narrow is None:
            raise EditError(f"There is no free space near {anchor.reference}. Give x and y instead.")
        return narrow

    def _page(self, sheet: str) -> Box:
        if sheet not in self._pages:
            self._pages[sheet] = page_frame(self._view(sheet), _MARGIN) or Box(0, 0, 420 * MM, 297 * MM)
        return self._pages[sheet]

    def _taken(self, sheet: str) -> List[Box]:
        return [box for item in self._view(sheet).get_items() if (box := item_box(item)) is not None]

    def _has_room(self, sheet: str, area: Box) -> bool:
        return self._page(sheet).contains(area) and not any(area.overlaps(box) for box in self._taken(sheet))

    def _free_area(self, sheet: str, area: Box, anchor: Optional[Box], wanted: Optional[Box] = None) -> Point:
        """Return how far to move *area* to a free place, close to *anchor* or to *wanted*, or else at the top left."""
        page = self._page(sheet).grown(-2 * GRID)
        taken = self._taken(sheet)
        # The title block of KiCad's own drawing sheet.
        taken.append(Box(page.right - 108 * MM, page.bottom - 34 * MM, page.right, page.bottom))
        stride, margin = 4 * GRID, 3 * GRID
        width, height = area.right - area.left, area.bottom - area.top
        places = [
            (left, top)
            for top in range(page.top + stride, page.bottom - height, stride)
            for left in range(page.left + stride, page.right - width, stride)
        ]
        if wanted is not None:
            places.sort(key=lambda place: abs(place[0] - wanted.left) + abs(place[1] - wanted.top))
        elif anchor is not None:
            def distance(place: Point) -> Tuple[int, bool, bool]:
                across = max(place[0] - anchor.right, anchor.left - place[0] - width, 0)
                down = max(place[1] - anchor.bottom, anchor.top - place[1] - height, 0)
                level = abs(place[1] - anchor.top)
                return across + 2 * down + level // 2, place[0] < anchor.left, place[1] < anchor.top

            places.sort(key=distance)
        for left, top in places:
            place = Box(left, top, left + width, top + height).grown(margin)
            if not any(place.overlaps(box) for box in taken):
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
        if lib_id not in self._library:
            try:
                self._library[lib_id] = self._kicad.get_library_symbol(lib_id)
            except KipyError as exc:
                raise EditError(
                    f"The library symbol {lib_id!r} was not found. Use library_search to find the right one."
                ) from exc
        return self._library[lib_id]

    def _add_symbol(
        self, lib_id: str, name: str = "", near: str = "", x: Optional[float] = None, y: Optional[float] = None,
        rotation: float = 0, mirror: str = "", unit: int = 1, reference: str = "", value: Optional[str] = None,
        footprint: Optional[str] = None, fields: Optional[Dict[str, str]] = None, dnp: Optional[bool] = None,
        sheet: Optional[str] = None,
    ) -> str:
        definition = self._library_symbol(lib_id)
        anchor = self._unit(near) if near else None
        sheet_name = self._sheet_of(anchor) if anchor is not None and sheet is None else self._sheet_name(sheet)
        turns = quarter_turns(rotation)
        if not 1 <= unit <= max(definition.unit_count, 1):
            raise EditError(f"{lib_id} has {definition.unit_count} units, not a unit {unit}.")
        # Who asks for the same at the same place on two uses of a sheet wants it once in each, and has that with the first.
        asked = (
            self._sheets[sheet_name].filename, lib_id, unit, value, footprint, str(fields), dnp,
            anchor.id.value if anchor is not None else "", x, y,
        )
        there, with_it = self._there_already(asked, sheet_name)
        if there and reference in ("", there):
            self._asked[asked].setdefault(sheet_name, []).append(there)
            if name:
                self._names[name], self._units[name] = there, unit
            if there.startswith("#"):  # nobody sees the reference of a supply
                there = with_it = lib_id.partition(":")[2]
            return f"{there} on {sheet_name} is there with {with_it} on the other sheet, as both are the same drawing"

        if x is not None and y is not None:
            position = snap(x * MM), snap(y * MM)
        elif anchor is not None:
            area = turned_box(drawing_box(definition, unit), turns)
            texts = [reference or definition.reference_field.text.value + "00", definition.value_field.text.value if value is None else value]
            position = self._free_place(sheet_name, anchor, area, texts)
        elif x is None and y is None:
            position = self._free_area(sheet_name, turned_box(drawing_box(definition, unit), turns), None)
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
            self._names[name], self._units[name] = reference, unit
        changed = False
        if mirror:
            changed |= set_mirror(symbol, mirror)
        changed |= set_fields(symbol, value=value, footprint=footprint, fields=fields, dnp=dnp)
        if changed:
            self._update(sheet_name, [symbol])
        self._added.append((sheet_name, symbol.id.value))
        self._asked.setdefault(asked, {}).setdefault(sheet_name, []).append(reference)
        self._join_wires(sheet_name, [pin.position for pin in symbol_pins(symbol) if pin.active])
        shown = f" ({symbol.value})" if symbol.value else ""
        where = f"near {self._shown(near)}" if anchor is not None and x is None else f"at {mm(position[0])}, {mm(position[1])}"
        return f"Add {reference}{shown} from {lib_id} {where}" + (f" on {sheet_name}" if sheet_name != "/" else "") + self._said_elsewhere([reference])

    def _tidy_texts(self) -> None:
        """Move the reference and value of added and moved parts that ended up on top of something."""
        for sheet in dict.fromkeys(name for name, _ in self._added):
            page = page_frame(self._view(sheet))
            items = {item.id.value: item for item in self._view(sheet).get_items()}
            boxes = {name: _drawn_boxes(item) for name, item in items.items()}
            for symbol in (items[name] for where, name in dict.fromkeys(self._added) if where == sheet and name in items):
                name = symbol.id.value
                now = {
                    field: box for field in ("reference_field", "value_field")
                    if (box := field_box(symbol, getattr(symbol, field), height=1.0))
                }
                others = [box for other, drawn in boxes.items() if other != name for box in drawn]
                if name in self._turned and (body := symbol_outline(symbol)):  # its texts are where they were
                    others.append(Box.around(body).grown(-GRID // 4))

                def crowded(shown: Sequence[Box]) -> int:
                    return (
                        sum(text.overlaps(box) for text in shown for box in others) + sum(a.overlaps(b) for a, b in zip(shown, shown[1:]))
                        + (0 if page is None else sum(not page.contains(text) for text in shown))
                    )

                best = crowded(list(now.values()))
                if symbol.reference.startswith("#") or not best:
                    continue
                texts = [getattr(symbol, field).text.value for field in now]
                for places in text_choices(symbol_box(symbol), len(texts)):
                    left = crowded([place.box(text) for place, text in zip(places, texts)])
                    if left >= best:
                        continue
                    best = left
                    for field, place in zip(now, places):
                        place_text(symbol, field, place)
                    if not best:
                        break
                self._update(sheet, [symbol])
                boxes[name] = _drawn_boxes(symbol)

    # -------------------------------------------------------------- blocks

    def _add_block(
        self, parts: Sequence[Dict[str, Any]], connections: Sequence[Dict[str, Any]], near: str = "",
        x: Optional[float] = None, y: Optional[float] = None, sheet: Optional[str] = None,
    ) -> str:
        check_block(parts, connections)
        if self._uses():
            self._only_once(parts, connections, self._sheet_of(self._unit(near)) if near and sheet is None else self._sheet_name(sheet))
        return self._add_parts(parts, connections, near, x, y, sheet)

    def _only_once(self, parts: Sequence[Dict[str, Any]], connections: Sequence[Dict[str, Any]], sheet: str) -> None:
        """Refuse a block for *sheet* that is there already, as the same one was asked for on another use of the sheet."""
        own = {str(part["name"]) for part in parts}
        ends: Set[Any] = {short(str(connection["net"])) for connection in connections if connection.get("net")}
        for name in (str(name) for connection in connections for name in connection["pins"]):
            if name.partition(".")[0] not in own:
                symbol, pin = self._pin(name)
                ends.add((symbol.id.value, pin.number))
        alike = tuple(sorted((str(part.get("lib_id")), str(part.get("value"))) for part in parts))
        done = self._asked.setdefault((self._sheets[sheet].filename, alike, frozenset(ends)), {})
        if other := next((name for name in done if name != sheet), ""):
            raise EditError(
                f"{other} and {sheet} are the same drawing, so this block is on {sheet} already, with the one for {other}. "
                f"Leave out what is for {sheet}."
            )
        done[sheet] = []

    def _add_parts(
        self, parts: Sequence[Dict[str, Any]], connections: Sequence[Dict[str, Any]], near: str,
        x: Optional[float], y: Optional[float], sheet: Optional[str],
    ) -> str:
        anchor = self._unit(near) if near else None
        sheet_name = self._sheet_of(anchor) if anchor is not None and sheet is None else self._sheet_name(sheet)
        members = self._block_parts(parts)
        nets, outside = self._block_nets(sheet_name, members, connections)
        try:
            drawing = arrange([member.shown for member in members], nets)
        except NoRoom as exc:
            raise EditError(f"{exc} Add the parts one by one with add_symbol and connect.") from exc

        moved = ""
        if x is not None and y is not None:
            shift = snap((x * MM - drawing.box.left) / 2) * 2, snap((y * MM - drawing.box.top) / 2) * 2
            wanted = drawing.box.moved(*shift)
            if not self._has_room(sheet_name, wanted):
                # Nobody knows before how large a block gets, so x and y say about where it goes.
                try:
                    shift = self._free_area(sheet_name, drawing.box, None, wanted)
                except EditError:
                    pass  # as asked, and what it touches decides
                else:
                    box = drawing.box.moved(*shift)
                    moved = f" at {mm(box.left)}, {mm(box.top)}, because it has no room at {x:g}, {y:g}"
        else:
            try:
                shift = self._free_area(sheet_name, drawing.box, item_box(anchor) if anchor is not None else None)
            except EditError:
                halves = self._halves(parts, connections)
                if not halves:
                    raise
                return ". ".join(self._add_parts(*half, near, None, None, sheet_name) for half in halves)
        before = pin_nets(self._schematic)
        self._draw_block(sheet_name, members, nets, drawing, shift)
        self._check_block(members, nets, drawing.names, before)
        for text, net, pin in outside:
            symbol, found = self._pin(pin)
            reference = getattr(symbol, "reference", "")  # a sheet has none
            now = pin_nets(self._schematic).get((reference, found.number), "")
            if now != net and short(now) != text:
                self._unmark(self._sheet_of(symbol), found)
                self._join_net(self._sheet_of(symbol), found, net)

        shown = dict.fromkeys(
            member.reference + (f" ({member.part['value']})" if member.part.get("value") else "")
            for member in members if not member.reference.startswith("#")
        )
        where = f" near {self._shown(near)}" if near and not moved else ""
        return f"Add {', '.join(shown) or 'symbols'}, connected as a block{where}" + (
            f" on {sheet_name}" if sheet_name != "/" else ""
        ) + moved + self._said_elsewhere(member.reference for member in members)

    def _halves(
        self, parts: Sequence[Dict[str, Any]], connections: Sequence[Dict[str, Any]],
    ) -> List[Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]]:
        """Cut a block that is too large for the sheet in two, where only names connect the halves."""
        names = list(dict.fromkeys(str(part["name"]) for part in parts))

        def users(connection: Dict[str, Any]) -> List[str]:
            return [name for pin in connection["pins"] if (name := str(pin).partition(".")[0]) in names]

        def is_supply(net: str) -> bool:
            return is_ground(net) or rail_voltage(net) is not None or bool(self._power_symbol(net))

        for holds in (lambda net: not net or not is_supply(net), lambda net: not net):
            group = {name: number for number, name in enumerate(names)}
            for connection in connections:
                if holds(str(connection.get("net", ""))) and (together := {group[name] for name in users(connection)}):
                    group = {name: min(together) if number in together else number for name, number in group.items()}
            if len(set(group.values())) > 1:
                break
        else:
            return []
        # The order of the parts says best what belongs together.
        order = sorted(set(group.values()))
        sizes = [sum(number <= cut for number in group.values()) for cut in order[:-1]]
        cut = min(zip(sizes, order), key=lambda entry: abs(2 * entry[0] - len(names)))[1]
        halves = []
        for first in (True, False):
            mine = {name for name, number in group.items() if (number <= cut) == first}
            nets = []
            for connection in connections:
                pins = [pin for pin in connection["pins"] if (name := str(pin).partition(".")[0]) in mine or first and name not in names]
                if pins:
                    nets.append({**connection, "pins": pins})
            halves.append(([part for part in parts if str(part["name"]) in mine], nets))
        return halves

    def _block_parts(self, parts: Sequence[Dict[str, Any]]) -> List["_Member"]:
        """Look up the parts of a block and give them references."""
        power, members, references = power_types(), [], {}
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
        self, sheet: str, members: List["_Member"], connections: Sequence[Dict[str, Any]],
    ) -> Tuple[List[BlockNet], List[Tuple[str, str, str]]]:
        """Return the nets of a block on *sheet*, and the pins outside of it with the net they get: its name there and the whole one.

        Adds a unit of a part to *members* when a pin on it is used.
        """
        groups: List[Tuple[str, set]] = []
        outside: List[Tuple[str, str, str]] = []
        there = {member.name for member in members} | {symbol.reference for symbol in self.symbols} | self._names.keys()
        for name in (str(name) for connection in connections for name in connection["pins"]):
            if "." in name and (part := name.partition(".")[0]) not in there:
                raise EditError(f"There is no part {part!r} in this block or in the design.")
        for connection in connections:
            whole, pins = str(connection.get("net") or "") or self._net_outside(members, connection["pins"]), set()
            net = self._name_for_new_parts(sheet, whole) if whole else ""
            for name in connection["pins"]:
                part, _, pin = str(name).partition(".")
                own = [member for member in members if member.name == part]
                if own:
                    pins.add(self._block_pin(members, own, pin))
                else:
                    self._pin(name)  # says what is wrong with it
                    outside.append((net, whole, name))
            for other in [g for g in groups if g[1] & pins or net and g[0] == net]:
                if net and other[0] and other[0] != net:
                    raise EditError(f"{other[0]} and {net} are connected to the same pin.")
                groups.remove(other)
                net, pins = net or other[0], pins | other[1]
            groups.append((net, pins))
        return [self._block_net(net, sorted(pins)) for net, pins in groups if pins], outside

    def _net_outside(self, members: List["_Member"], pins: Sequence[str]) -> str:
        """Return the net that a connection without a net gets from a pin outside of the block, ``""`` when it has none."""
        found: Dict[str, str] = {}
        for name in pins:
            if str(name).partition(".")[0] not in {member.name for member in members}:
                symbol, pin = self._pin(name)
                net = self._nets().pins.get((getattr(symbol, "reference", ""), pin.number), "")
                if not net:
                    raise EditError(f"Give the connection with {name} a net, as that pin has none yet.")
                found[net] = str(name)
        if len(found) > 1:
            raise EditError(f"{' and '.join(found.values())} are on different nets, {' and '.join(found)}. Give the connection the net that all get.")
        return next(iter(found), "")

    def _block_pin(self, members: List["_Member"], own: List["_Member"], wanted: str) -> Tuple[str, str]:
        first = own[0]
        pins = definition_pins(first.definition)
        number = pins[pick_pin(pins, first.name, wanted)].number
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
            definition = self._library_symbol(lib_id)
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
                set_mirror(symbol, place.mirror)
            set_fields(
                symbol, value=part.get("value"), footprint=part.get("footprint"), fields=part.get("fields"),
                dnp=part.get("dnp"),
            )
            for field, text in zip(member.text_fields, place.texts):
                place_text(symbol, field, text.moved(dx, dy))
            self._update(sheet, [symbol])
            self._names[member.name], self._units[member.name] = member.reference, member.unit
        ends = []
        for net, (px, py), turns in drawing.symbols:
            ends.append((px + dx, py + dy))
            self._place_power(sheet, nets[net].name, ends[-1], turns)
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
        symbol = view.get_items_by_id(symbol.id)[0]
        self._number_uses(sheet, symbol)
        return symbol

    def _place_power(self, sheet: str, net: str, position: Point, turns: int, reference: str = "") -> None:
        """Place the symbol of the supply *net*.  It gets that name where the one in the library stands for another net."""
        lib_id = self._power_symbol(net) or "power:VCC"
        symbol = self._place(sheet, lib_id, position, turns, 1, reference or self._next_reference("#PWR"))
        if symbol.value != net:
            set_text(symbol, "value_field", net)
            self._update(sheet, [symbol])

    def _update(self, sheet: str, symbols: Iterable[Any]) -> None:
        copies = []
        for symbol in symbols:
            copy = type(symbol)(symbol.proto)
            copy.proto.ClearField("definition")  # see changeset._sendable
            copies.append(copy)
        self._view(sheet).update_items(copies)
        self._symbols = None

    def _edit_symbol(
        self, reference: str = "", references: Sequence[str] = (), new_reference: str = "", value: Optional[str] = None,
        footprint: Optional[str] = None, fields: Optional[Dict[str, str]] = None, dnp: Optional[bool] = None,
    ) -> str:
        if bool(reference) == bool(references) or isinstance(references, str):
            raise EditError('Say which part with reference, or which parts with references, for example ["C1", "C2"].')
        names = [reference] if reference else list(dict.fromkeys(references))
        if new_reference and len(names) > 1:
            raise EditError("new_reference is for one part.")
        units = [unit for name in names for unit in self._find(name)]
        if new_reference and any(s.reference == new_reference for s in self.symbols):
            raise EditError(f"{new_reference} is already used.")
        changes = {"value": value, "footprint": footprint, **(fields or {})}
        changed: Dict[str, List[Any]] = {}
        for symbol in units:
            before = symbol.proto.SerializeToString()
            set_fields(symbol, value=value, footprint=footprint, fields=fields, dnp=dnp)
            if symbol.proto.SerializeToString() != before:
                changed.setdefault(self._sheet_of(symbol), []).append(symbol)
        for sheet, symbols in changed.items():
            self._update(sheet, symbols)
        if new_reference:
            self._rename({units[0].reference: new_reference})
        said = [f"{name} to {text or 'empty'}" for name, text in changes.items() if text is not None]
        if new_reference:
            said.append(f"reference to {new_reference}")
        if dnp is not None:
            said.append("do not populate" if dnp else "populate")
        if not said:
            raise EditError("Nothing to change was given.")
        # The user reads this before they place the draft, so all parts are named.
        shown = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]} ({len(names)} parts):"
        return f"Set {shown} {', '.join(said)}"

    def with_parts_apart(self, nets: PinNets) -> PinNets:
        """Return the *nets* from before the edits, with a name for each part that shared its reference with others."""
        if not self._told_apart:
            return nets
        return {
            (self._told_apart.get((sheet, symbol), reference), number): net
            for (sheet, symbol, reference, number), net in self._at_start.items()
        }

    def _parts(self) -> Dict[str, List[Any]]:
        """Return the units of each part, by its reference.  Where several have the same, all but one get another name.

        Of those with a number the first keeps it.  Units belong together when
        they are of the same kind and none is there twice, as KiCad does it.
        """
        parts: Dict[str, List[Any]] = {}
        alike: Dict[str, List[str]] = {}
        order = {name: number for number, name in enumerate(self._sheets)}
        for symbol in sorted(self.symbols, key=lambda s: (order[self._sheet_of(s)], s.position.y, s.position.x, s.id.value)):
            reference, kind = symbol.reference, (str(symbol.definition.id), symbol.value)
            names = alike.setdefault(reference, [])
            name = next((
                one for one in names if all(unit.unit != symbol.unit for unit in parts[one])
                and (str(parts[one][0].definition.id), parts[one][0].value) == kind
            ), None)
            if name is None:
                # A sheet that is used twice has the same symbols twice.
                name = reference if not names else told_apart(reference, f"{symbol.id.value}{order[self._sheet_of(symbol)]}")
                names.append(name)
                parts[name] = []
            parts[name].append(symbol)
        return parts

    def _rename(self, new: Dict[str, str], parts: Optional[Dict[str, List[Any]]] = None) -> None:
        """Give parts the references *new*, by the ones they have.  All at once, so two can change places.

        *parts* has the units of each by its name, when some have the same reference.
        """
        changed: Dict[str, List[Any]] = {}
        pins: Dict[PinKey, PinKey] = {}
        for symbol, called in [(unit, name) for name, units in parts.items() for unit in units] if parts else [
            (symbol, symbol.reference) for symbol in self.symbols
        ]:
            if name := new.get(called):
                pins.update({(name, pin.number): (called, pin.number) for pin in symbol.definition.pins})
                if called != symbol.reference:
                    self._told_apart[sheet_key(symbol.path), symbol.id.value] = called
                set_text(symbol, "reference_field", name)
                changed.setdefault(self._sheet_of(symbol), []).append(symbol)
        for sheet, symbols in changed.items():
            self._update(sheet, symbols)
        self._exchanged.append(({*new}, pins))
        self._names = {name: new.get(reference, reference) for name, reference in self._names.items()}
        first = {old: name for old, name in new.items() if old not in self.renamed.values()}
        self.renamed = {**{old: new.get(now, now) for old, now in self.renamed.items()}, **first}

    def _renumber(
        self, references: Sequence[str] = (), prefix: Any = (), start: int = 1, by: str = "rows", sheet: Optional[str] = None,
    ) -> str:
        if by not in ("rows", "columns", "number", "missing"):
            raise EditError(
                "by must be rows (from left to right, row by row), columns (from top to bottom, column by column), number, which "
                "keeps the order and closes the gaps, or missing, only for parts without a number of their own."
            )
        if isinstance(start, bool) or not isinstance(start, int) or start < 0:
            raise EditError("start must be a whole number.")
        if isinstance(references, str):
            references = [references] if references not in ("", "all") else []
        chosen = {unit.reference for name in references for unit in self._called(str(name))}
        prefixes = {str(one).rstrip("?*") for one in ([prefix] if isinstance(prefix, str) else prefix) if one}
        only = self._sheet_name(sheet) if sheet else ""
        sheets = {name: number for number, name in enumerate(self._sheets)}
        parts = self._parts()
        has_own = {name: has_number(name) and name == units[0].reference for name, units in parts.items()}
        first: Dict[str, Tuple[int, int, int, int]] = {}
        for name, units in parts.items():
            kind, number = _kind(units[0].reference), reference_key(units[0].reference)[1]
            if name.startswith("#") or prefixes and kind not in prefixes or chosen and units[0].reference not in chosen:
                continue
            if by == "missing" and has_own[name]:
                continue
            for symbol in units:
                where = self._sheet_of(symbol)
                if only and where != only:
                    continue
                along, across = symbol.position.x, symbol.position.y
                if by == "columns":
                    along, across = across, along
                # Parts in a row are seldom at exactly the same height.
                key = (1, sheets[where], round(across / (10 * GRID)), along)
                if by == "number" and has_own[name]:
                    key = (0, 0, 0, number)
                first[name] = min(first.get(name, key), key)
        if not first:
            raise EditError(
                "All of these parts have a number of their own." if by == "missing" else
                "There are no such parts. Give references, a prefix such as \"R\", a sheet, or nothing for all parts."
            )
        kept = {name for name in parts if name not in first}
        new: Dict[str, str] = {}
        following: Dict[str, int] = {}
        for reference in sorted(first, key=lambda name: (first[name], reference_key(name))):
            kind = _kind(parts[reference][0].reference)
            number = following.get(kind, start)
            while f"{kind}{number}" in kept:
                number += 1
            new[reference], following[kind] = f"{kind}{number}", number + 1
        new = {old: name for old, name in new.items() if old != name}
        if not new:
            raise EditError("These parts have those references already.")
        self._rename(new, parts)
        others = sorted((name for name in new if has_own[name]), key=reference_key)
        given = sorted((name for name in new if not has_own[name]), key=lambda name: reference_key(new[name]))
        said = []
        for names, does, shown in (
            (others, "renumber", [f"{old} is {new[old]}" for old in others]),
            # The value tells the user which one it is.
            (given, "give a number to", [new[name] + (f" ({value})" if (value := parts[name][0].value) else "") for name in given]),
        ):
            if names:
                said.append(f"{does} {len(names)} part{'s' if len(names) > 1 else ''}: {', '.join(shown)}")
        return _capital("; ".join(said))

    def _connect(self, pins: Sequence[str], net: str = "") -> str:
        if isinstance(pins, str) or not pins:
            raise EditError('pins must be a list, for example ["R1.2", "C3.1"].')
        found = [self._pin(name) for name in pins]
        for symbol, pin in found:
            self._unmark(self._sheet_of(symbol), pin)
        if net:
            for symbol, pin in found:
                self._join_net(self._sheet_of(symbol), pin, net)
            return f"Connect {', '.join(map(self._shown, pins))} to {net}"
        if len(found) < 2:
            raise EditError("Give two or more pins, or the net to connect the pin to.")
        if boxes := [name for name, (symbol, _) in zip(pins, found) if type(symbol).__name__ == "SheetSymbol"]:
            raise EditError(f"{boxes[0]} is the pin of a sheet. Give a net to connect it.")
        sheets = {self._sheet_of(symbol) for symbol, _ in found}
        if len(sheets) > 1:
            raise EditError("These pins are on different sheets. Give a net to connect them by name.")
        for (_, a), (_, b) in zip(found, found[1:]):
            self._wire_or_name(next(iter(sheets)), a, b)
        return f"Connect {' to '.join(map(self._shown, pins))}"

    def _name_net(self, sheet: str, pin: Pin, net: str) -> None:
        """Give the net at *pin* a name, drawn the way this design does it."""
        local = short(net)
        if self._power_symbol(net):
            self._add_power(sheet, pin, net)
            return
        kind, shape = self._label_kind(net), "passive"
        if kind == "local" and (shape_of_pin := self._missing_label(sheet, local)):
            kind, shape = "hierarchical", shape_of_pin
        self._label_pin(sheet, local, pin, kind, shape)

    def _missing_label(self, sheet: str, name: str) -> str:
        """Return the shape of the pin *name* of a sheet when no label in the sheet belongs to it, or else ``""``."""
        box = next((
            box for parent in self._sheets for box in self._view(parent).get_sheet_symbols()
            if f"{parent}{box.name_field.text.value}/" == sheet
        ), None)
        shapes = {number: shape for shape, number in SHAPES.items()}
        pin = next((pin for pin in box.pins if pin.text.value == name), None) if box is not None else None
        if pin is None or any(
            type(label).__name__ == "HierarchicalLabel" and label.text.value == name for label in self._view(sheet).get_labels()
        ):
            return ""
        return shapes.get(pin.shape, "passive")

    def _label_kind(self, net: str) -> str:
        """Return the kind of label that the design uses for *net*."""
        is_global = any(
            label.text.value == net and type(label).__name__ == "GlobalLabel"
            for name in self._sheets for label in self._view(name).get_labels()
        )
        return "global" if is_global else "local"

    def _power_symbol(self, net: str) -> str:
        """Return the library symbol that stands for the supply *net*, or ``""``."""
        def placed() -> Dict[str, str]:
            power = power_types()
            return {
                symbol.value: f"{symbol.definition.id.library}:{symbol.definition.id.name}" for symbol in reversed(self.symbols)
                if symbol.definition.type in power and symbol.definition.id.library
            }

        if lib_id := self._from_symbols("supplies", placed).get(net):
            return lib_id
        if net not in self._no_supplies:
            try:
                self._library_symbol(f"power:{net}")
                return f"power:{net}"
            except EditError:
                self._no_supplies.add(net)
        return ""

    def _add_power(self, sheet: str, pin: Pin, net: str) -> None:
        definition = self._library_symbol(self._power_symbol(net))
        box = drawing_box(definition)
        natural = (0, 1) if box.bottom > -box.top else (0, -1)
        end, (across, _) = pin.position, pin.outward
        if pin.outward[1]:
            turns = 0 if pin.outward == natural else 2
            if self._pin_key(pin)[0].startswith("#"):
                # ERC does not see a symbol right on a PWR_FLAG as connected.
                end = (end[0], end[1] + pin.outward[1] * 2 * GRID)
                self._add_wires(sheet, [(pin.position, end)])
        else:
            # Beside a part the symbol stays upright, on a short wire.
            turns = 0
            ends = [(pin.position[0] + across * steps * GRID, pin.position[1]) for steps in (2, 1, 3, 4)]
            if self._share_power(sheet, pin, ends[0], net):
                return
            for end in ends:
                steps = range(1, abs(end[0] - pin.position[0]) // GRID + 1)
                if self._is_free(sheet, [(pin.position[0] + across * step * GRID, end[1]) for step in steps]):
                    self._add_wires(sheet, [(pin.position, end)])
                    break
            else:
                end, turns = pin.position, 1 if (across < 0) == (natural == (0, -1)) else 3
        self._place_power(sheet, net, end, turns)
        self._join_wires(sheet, [end])

    def _is_free(self, sheet: str, points: Collection[Point], but: str = "") -> bool:
        """True when nothing at *points* would connect to what gets there.  The symbol with the id *but* does not count."""
        view = self._view(sheet)
        there = {(label.position.x, label.position.y) for label in [*view.get_labels(), *view.get_no_connects()]}
        there |= {
            pin.position for symbol in self.symbols if symbol.id.value != but and self._sheet_of(symbol) == sheet
            for pin in symbol_pins(symbol) if pin.active
        }
        there |= {pin.position for pin in self._pins_of_sheets(sheet)}
        wires = self._wires(view)
        return there.isdisjoint(points) and not any(point in wire or on_wire(point, wire) for point in points for wire in wires)

    def _share_power(self, sheet: str, pin: Pin, end: Point, net: str) -> bool:
        """Lead a pin to the power symbol of the pin above or below it, where a second one would lie on it."""
        wires = self._wires(self._view(sheet))
        for symbol in self.symbols:
            x, y = symbol.position.x, symbol.position.y
            if symbol.value == net and x == end[0] and 0 < abs(y - end[1]) < 4 * GRID and self._power_name(symbol) \
                    and self._sheet_of(symbol) == sheet and not _runs_along([pin.position, end, (x, y)], wires):
                nets = pin_nets(self._schematic)
                allowed = {self._pin_key(pin), *(key for key, name in nets.items() if name == net)}
                if self._try_route(sheet, [pin.position, end, (x, y)], pin, allowed) is None:
                    return True
        return False

    def _try_route(self, sheet: str, route: Sequence[Point], pin: Pin, allowed: Collection[PinKey]) -> Optional[Set[PinKey]]:
        """Draw a wire from *pin* and keep it if it reaches *allowed* pins only.  Return the others, or ``None``."""
        wires = self._add_wires(sheet, list(zip(route, route[1:])))
        after = pin_nets(self._schematic)
        net = after.get(self._pin_key(pin))
        touched = {other for other, name in after.items() if name == net} - set(allowed)
        if not touched and all(after.get(other) == net for other in allowed if other in after):
            return None
        self._view(sheet).remove_items(wires)
        return touched

    def _wire_pins(self, sheet: str, a: Pin, b: Pin, *, clean: bool = False, net: str = "") -> None:
        """Draw a wire between two pins that touches nothing else, and with *clean* does not run across a part.

        *net* is what *b* is on, where that is the pin of a sheet.
        """
        if a.position == b.position:
            return
        before = pin_nets(self._schematic)
        ends = {self._pin_key(a), self._pin_key(b)}
        own_nets = {before.get(end) for end in ends} | ({net} if net else set())
        # The pins that may be on the net afterwards.
        expected = ends | {pin for pin, net in before.items() if net in own_nets}

        view = self._view(sheet)
        parts = [symbol_box(s).grown(-GRID // 4) for s in self.symbols if self._sheet_of(s) == sheet]
        # KiCad makes one wire of two that lie on each other, and a trial could not be taken back.
        wires_there = self._wires(view)
        ways = _routes(a, b)
        # With room for the ways around a part.
        area = Box.around([a.position, b.position, *(point for way in ways for point in way)]).grown(20 * GRID)
        texts = [box.grown(-GRID // 4) for box in self._texts_near(sheet, area)]
        if ways and all(_crossings(route, parts) for route in ways):
            ways += _detours(a, b, ways, parts)
        hits = {tuple(route): (_crossings(route, parts), _crossings(route, texts), len(route)) for route in ways}
        free = [route for route in ways if not _runs_along(route, wires_there) and not (clean and hits[tuple(route)][0])]
        routes = sorted(free, key=lambda route: hits[tuple(route)])
        touched: Set[PinKey] = set()
        for route in routes[:12]:
            result = self._try_route(sheet, route, a, expected)
            if result is None:
                return
            touched = result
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
        points = [point for point in dict.fromkeys(points) if any(point in wire or on_wire(point, wire) for wire in wires)]
        if not points:
            return []
        have = {(j.position.x, j.position.y) for j in view.get_junctions()}
        pins = [pin.position for s in self.symbols if self._sheet_of(s) == sheet for pin in symbol_pins(s) if pin.active]
        needed = []
        for point in points:
            ends = sum(point in wire for wire in wires) + (1 if point in pins else 0)
            through = sum(on_wire(point, wire) for wire in wires)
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
        if shape not in SHAPES:
            raise EditError(f"shape must be one of {', '.join(SHAPES)}.")
        if direction and direction not in _DIRECTIONS:
            raise EditError("direction must be left, right, up or down.")
        spin = _DIRECTIONS.get(direction, 3)
        if pin:
            symbol, found = self._pin(pin)
            name, point = self._sheet_of(symbol), found.position
            self._unmark(name, found)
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
            label.shape = SHAPES[shape]
        self._view(sheet).create_items(label)

    def _label_pin(self, sheet: str, text: str, pin: Pin, kind: str = "local", shape: str = "passive") -> None:
        """Write a label at *pin*: away from the part, or to a side where that would run across something."""
        outward = _OUTWARD.get(pin.outward, 3)
        upright = outward in (2, 4)
        spins = [outward, *((3, 1) if upright else (2, 4))]
        boxes = {spin: label_box(kind, text, pin.position, spin).grown(-GRID // 4) for spin in spins}
        area = Box.around([pin.position]).grown(text_width(text) + 2 * GRID)
        there = [Box.around(wire).grown(1) for wire in self._wires(self._view(sheet))] + self._texts_near(sheet, area)
        for symbol in self._symbols_near(sheet, area):
            # The part itself is only in the way with its body.
            own = any(one.position == pin.position for one in symbol_pins(symbol))
            if body := symbol_outline(symbol):
                there.append(Box.around(body) if own else symbol_box(symbol))
        page = self._page(sheet)
        spin = min(spins, key=lambda one: (not page.contains(boxes[one])) + sum(box.overlaps(boxes[one]) for box in there))
        self._label(sheet, text, pin.position, kind, spin, shape)

    def _symbols_near(self, sheet: str, area: Box) -> List[Any]:
        """Return the symbols on *sheet* that may reach into *area*, or a text of theirs."""
        about = area.grown(40 * GRID)
        return [
            symbol for symbol in self.symbols
            if about.contains(Box.around([(symbol.position.x, symbol.position.y)])) and self._sheet_of(symbol) == sheet
        ]

    def _texts_near(self, sheet: str, area: Box) -> List[Box]:
        """Return the areas of the texts of symbols and the labels on *sheet* in *area*."""
        boxes = [field_box(symbol, field, height=1.2) for symbol in self._symbols_near(sheet, area) for field in shown_fields(symbol)]
        boxes += map(item_box, self._view(sheet).get_labels())
        return [box for box in boxes if box is not None and box.overlaps(area)]

    def _add_no_connect(self, pins: Sequence[str]) -> str:
        from kipy.geometry import Vector2
        from kipy.schematic_types import NoConnectMarker

        if isinstance(pins, str) or not pins:
            raise EditError('pins must be a list, for example ["U1.7"], or ["U1"] for all open pins of a part.')
        parts = [str(name) for name in pins if not re.search("[.:]", str(name))]
        opened = {name: self._open_pins(name) for name in parts}
        nothing = [self._shown(name) for name in parts if not opened[name]]
        said = f"{' and '.join(nothing)} {'have' if len(nothing) > 1 else 'has'} no open pins: all are connected or marked already" if nothing else ""
        pins = [pin for name in pins for pin in opened.get(str(name), [name])]
        if not pins:
            self.notes.append(f"{said}.")
            return f"Mark nothing, as {said}"
        found = {name: self._pin(name) for name in pins}
        wirings = {sheet: self._wiring(sheet) for sheet in {self._sheet_of(symbol) for symbol, _ in found.values()}}
        for name, (symbol, pin) in found.items():
            wiring = wirings[self._sheet_of(symbol)]
            here = [anchor.kind for anchor in wiring.at(pin.position) if anchor.id not in (symbol.id.value, pin.id)]
            if "no_connect" in here:
                continue
            if here or wiring.has_wire(pin.position):
                raise EditError(f"{self._shown(name)} is connected. Take it off its net first, with disconnect.")
            marker = NoConnectMarker()
            marker.position = Vector2.from_xy(*pin.position)
            self._view(self._sheet_of(symbol)).create_items(marker)
        return f"Mark {', '.join(map(self._shown, pins))} as not connected" + (f"; {said}" if said else "")

    def _open_pins(self, reference: str) -> List[str]:
        """Return the pins of a part that lead nowhere and are not marked yet."""
        units, nets = self._find(reference), pin_nets(self._schematic)
        users = Counter(nets.values())
        found, needed = [], []
        for unit in units:
            wiring = self._wiring(self._sheet_of(unit))
            for pin in symbol_pins(unit):
                here = [anchor for anchor in wiring.at(pin.position) if anchor.id not in (unit.id.value, pin.id)]
                alone = users[nets.get((unit.reference, pin.number), "")] < 2
                if pin.active and alone and not here and not wiring.has_wire(pin.position):
                    (needed if _kind_of(unit, pin) in _NEEDS_A_NET else found).append((f"{unit.reference}.{pin.number}", pin.name))
        if needed:
            # A mark would only silence ERC about them.
            names = ", ".join(dict.fromkeys(f"{pin} ({name})" for pin, name in sorted(needed, key=lambda one: reference_key(one[0]))))
            left = (
                f"{names} {'are supply pins or inputs' if len(needed) > 1 else 'is a supply pin or an input'}, open and not marked. "
                "Connect what has to be connected; name a pin itself in pins if its datasheet says that it may stay open."
            )
            if not found:
                raise EditError(left)
            self.notes.append(left)
        return sorted(dict.fromkeys(pin for pin, _ in found), key=lambda name: reference_key(name.rpartition(".")[2]))

    def _add_text(
        self, text: str, x: Optional[float] = None, y: Optional[float] = None, near: str = "", size: Optional[float] = None,
        sheet: Optional[str] = None,
    ) -> str:
        from kipy.geometry import Vector2
        from kipy.schematic_types import SchematicText

        text = str(text).strip()
        if not text:
            raise EditError("text is empty.")
        if size is not None and (isinstance(size, bool) or not isinstance(size, (int, float)) or not 0.5 <= size <= 50):
            raise EditError("size is the height of the letters in mm, 1.27 by default.")
        anchor = self._unit(near, first=True) if near else None
        name = self._sheet_of(anchor) if anchor is not None and sheet is None else self._sheet_name(sheet)
        item = SchematicText()
        content, height = item.text, GRID if size is None else round(size * MM)
        content.value = text
        attributes = content.attributes
        attributes.size = Vector2.from_xy(height, height)
        attributes.horizontal_alignment, attributes.vertical_alignment = 1, 1  # so that x and y are its upper left corner
        content.attributes = attributes
        item.text = content
        if x is not None and y is not None:
            left, top = snap(x * MM), snap(y * MM)
        elif x is None and y is None:
            left, top = self._free_area(name, text_offsets(content, text, 1.6), item_box(anchor) if anchor is not None else None)
        else:
            raise EditError("Give x and y, near a part, or neither for a free place.")
        item.position = Vector2.from_xy(left, top)
        self._view(name).create_items(item)
        said = " ".join(text.split())
        where = f"near {self._shown(near)}" if anchor is not None and x is None else f"at {mm(left)}, {mm(top)}"
        return f"Write \u201c{said if len(said) <= 80 else said[:79] + chr(0x2026)}\u201d {where}" + (f" on {name}" if name != "/" else "")

    def _set_title_block(self, **more: Any) -> str:
        return set_titles(self._schematic, **more)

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
        if along := [reference for reference in references if reference in self._gone_along]:
            references = [reference for reference in references if reference not in along]
            if not references and not ids:
                return f"{', '.join(along)} {'is' if len(along) == 1 else 'are'} gone with that, as both sheets are the same drawing"
        if references:
            before = self._nets()
            parts = {symbol.id.value: symbol for reference in references for symbol in self._find(reference)}
            off = self._with_uses((symbol.reference, pin.number) for symbol in parts.values() for pin in symbol_pins(symbol))
            self._gone_along |= {name for name, _ in off} - {symbol.reference for symbol in parts.values()}
            self._pull_out(list(parts.values()))
            self._hold_together(before, off)
            self._no_other_change(before, off=off)
        missing = set(ids)
        for name in self._sheets:
            view = self._view(name)
            items = [item for item in view.get_items() if item.id.value in missing]
            if items:
                view.remove_items(items)
                missing -= {item.id.value for item in items}
        if missing:
            raise EditError(
                f"There is no item with id {sorted(missing)[0]}. To take pins off a net, use disconnect: it removes the "
                "wires and labels that are not needed any more."
            )
        count = f"{len(ids)} item{'s' if len(ids) != 1 else ''}" if ids else ""
        return "Remove " + " and ".join(filter(None, [", ".join(references), count]))


    # -------------------------------------------------------------- sheets

    def _pins_of_sheets(self, sheet: str) -> List[Pin]:
        """Return the pins of the sheets below *sheet*."""
        return [pin for box in self._view(sheet).get_sheet_symbols() for pin in _sheet_pins(box)]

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
        anchor = self._unit(near) if near else None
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
            at = side or ("right" if shapes[name] == SHAPES["output"] else "left")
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
            None if rotation is None else quarter_turns(rotation), (part.get("mirror") or "").replace("none", ""),
        )


def _drawn_boxes(item: Any) -> List[Box]:
    """Return the areas an item covers, a symbol apart from its texts."""
    if type(item).__name__ == "SchematicSymbolInstance":
        texts = (field_box(item, field, height=1.0) for field in shown_fields(item))
        return [symbol_box(item), *(box for box in texts if box)]
    box = item_box(item)
    return [box.grown(1)] if box else []


def _check_keys(entry: Any, required: Tuple[str, ...], optional: Tuple[str, ...]) -> None:
    if not isinstance(entry, dict):
        raise EditError(f"{entry!r} must be an object with {', '.join(required)}.")
    if missing := [name for name in required if entry.get(name) is None]:
        raise EditError(f"{', '.join(missing)} is missing.")
    if unknown := [name for name in entry if name not in required + optional]:
        raise EditError(f"{', '.join(unknown)} is not used here. Allowed: {', '.join(required + optional)}.")


#: Models like to give these a name.  Only their parts have one, so it means nothing.
_WITHOUT_A_NAME = ("add_block", "add_ready")


#: Keys for one thing, and those for several.
_ONE_AND_MANY = (("net", "nets"), ("reference", "references"), ("pin", "pins"), ("id", "ids"), ("layer", "layers"))


def _one_or_many(arguments: Dict[str, Any], allowed: Tuple[str, ...]) -> None:
    """Take ``net`` for ``nets`` and the other way round, where an action knows only one of the two.

    Small models also give a list to ``reference`` where ``references`` is meant.
    """
    for one, many in _ONE_AND_MANY:
        several = isinstance(arguments.get(one), list)
        if one in arguments and (several or one not in allowed) and many in allowed and many not in arguments:
            value = arguments.pop(one)
            arguments[many] = value if several else [value]
        elif several and one in allowed:
            if len(arguments[one]) != 1:
                raise EditError(f"{one} takes one, not a list. Make a change for each.")
            arguments[one] = arguments[one][0]
        elif many in arguments and many not in allowed and one in allowed and one not in arguments:
            value = arguments[many]
            if isinstance(value, str) or isinstance(value, list) and len(value) == 1:
                arguments[one] = value if isinstance(value, str) else value[0]
                del arguments[many]


def check_edit(edit: Any, edits: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]]) -> Dict[str, Any]:
    """Return the arguments of *edit*, or say what is wrong with it."""
    if not isinstance(edit, dict):
        raise EditError("Each change must be an object with an action.")
    action = edit.get("action")
    if action not in edits:
        raise EditError(f"There is no action {action!r}. Use one of {', '.join(edits)}.")
    arguments = {k: v for k, v in edit.items() if k != "action" and v is not None}
    if action in _WITHOUT_A_NAME:
        arguments.pop("name", None)
    _one_or_many(arguments, sum(edits[action], ()))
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
            if "." not in str(pin):
                raise EditError(f"Write a pin as NAME.PIN, for example \"r.1\", not {pin!r}.")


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
            ways = [
                [(bx, ay)], [(ax, by)],
                [(middle_x, ay), (middle_x, by)], [(ax, middle_y), (bx, middle_y)],
            ]
            # Around what lies between two pins in line.
            aside = (4 * GRID, -4 * GRID)
            ways += [[(ax + d, ay), (ax + d, by)] for d in aside if ax == bx]
            ways += [[(ax, ay + d), (bx, ay + d)] for d in aside if ay == by]
            for corners in ways:
                route = _simplified([a.position, start, *corners, stop, b.position])
                if route not in routes and not _turns_back(route):
                    routes.append(route)
    return routes


def _detours(a: Pin, b: Pin, routes: Iterable[Sequence[Point]], boxes: Sequence[Box]) -> List[List[Point]]:
    """Return ways from *a* to *b* around those of *boxes* that the best of *routes* runs through.

    The output of an amplifier gets back to its input like this.
    """
    best = min(routes, key=lambda route: _crossings(route, boxes))
    hit = [box for box in boxes if _crossings(best, [box])]
    around, found = Box.around(point for box in hit for point in ((box.left, box.top), (box.right, box.bottom))), []
    # Close to the pins only where the part beside it has a wire already.
    for stub in (2 * GRID, GRID):
        (ax, ay), (bx, by) = ((pin.position[0] + pin.outward[0] * stub, pin.position[1] + pin.outward[1] * stub) for pin in (a, b))
        for apart in (2 * GRID, 4 * GRID, 6 * GRID):
            corners = [[(ax, y), (bx, y)] for y in (snap(around.top) - apart, snap(around.bottom) + apart)]
            corners += [[(x, ay), (x, by)] for x in (snap(around.left) - apart, snap(around.right) + apart)]
            ways = [_simplified([a.position, (ax, ay), *way, (bx, by), b.position]) for way in corners]
            found += sorted((way for way in ways if not _turns_back(way)), key=_length)
    return found


def _kind_of(symbol: Any, pin: Pin) -> int:
    """Return KiCad's number for the electrical type of a pin."""
    return next((one.electrical_type for one in symbol.definition.pins if one.id.value == pin.id), 0)


def _kind(reference: str) -> str:
    """Return ``R`` for ``R12`` and for ``R?``."""
    return reference_key(reference)[0].rstrip("?*")


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _length(route: Sequence[Point]) -> float:
    return sum(math.dist(*pair) for pair in zip(route, route[1:]))


def _turns_back(route: Sequence[Point]) -> bool:
    """True when *route* has a part that lies on the one before.  KiCad would make one wire of the two."""
    return any(p[0] == q[0] == r[0] or p[1] == q[1] == r[1] for p, q, r in zip(route, route[1:], route[2:]))


def _simplified(path: Sequence[Point]) -> List[Point]:
    """Drop the points of *path* that are not corners."""
    kept: List[Point] = []
    for point in path:
        if kept and point == kept[-1]:
            continue
        if len(kept) > 1 and on_wire(kept[-1], (kept[-2], point)):
            kept.pop()
        kept.append(point)
    return kept


def _crossings(route: Sequence[Point], boxes: Sequence[Box]) -> int:
    """Return how often *route* runs through one of *boxes*."""
    wires = [Box.around(pair).grown(1) for pair in zip(route, route[1:])]
    return sum(wire.overlaps(box) for wire in wires for box in boxes)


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
