"""Changes to connections that are there already.

Adding is easy: whatever meets in a point is connected.  To take a pin off a
net, to exchange a part or to move one, its wires and labels have to go
without the rest of the net falling apart.  Each edit here compares the nets
before and after, so that no other connection changes unseen.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Collection, Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple

from .changeset import SheetKey, sheet_key
from .circuit import reference_key
from .geometry import (
    GRID, MM, Box, Pin, Point, definition_pins, drawing_box, item_box, mm, snap, symbol_box, symbol_pins, turned,
)
from .kinds import listed
from .symbol_items import (
    SHAPES, EditError, PinKey, PinNets, pick_pin, power_types, quarter_turns, set_fields, set_mirror, set_text, shift,
    turned_box,
)
from .wiring import Anchor, Wiring

#: The text of a label, its class and its shape in KiCad's API, 0 without one.
LabelLook = Tuple[str, str, int]

_LABELS = {"LocalLabel": "local", "GlobalLabel": "global", "HierarchicalLabel": "hierarchical"}
#: Names that say nothing about a pin, as those of resistors and headers.
_NO_NAME = re.compile(r"~?|(PIN|PAD)?_?\d+")
#: Names that different makers use for the same pin.
_SAME_PIN = {"VI": "VIN", "IN": "VIN", "VO": "VOUT", "OUT": "VOUT", "VSS": "GND", "VCC": "VDD"}
#: Pins of which a part may have several that belong together.
_SHARED = re.compile(r"[ADP]?(GND|VDD)\w?|VIN|VOUT|EP|PAD")
#: Parts whose value says what they are, and not how large.
_NAMED_BY_VALUE = ("U", "Q", "D")


class Nets(NamedTuple):
    """What is connected, and what the nets are called on each sheet."""

    pins: PinNets
    labels: Dict[Tuple[SheetKey, str], LabelLook]


@dataclass
class _Link:
    """What a pin of a part is connected to."""

    net: str
    #: The pins that wires lead to from here.
    wired: Set[PinKey]
    #: Marked as not connected on purpose.
    marked: bool = False


def is_named(net: str) -> bool:
    """True when a net has a name that somebody gave it, and not KiCad."""
    return bool(net) and not net.startswith(("Net-(", "unconnected-("))


def _net_names(schematic: Any) -> Dict[Tuple[SheetKey, str], str]:
    """Return the net of every item, by its sheet and id."""
    return {
        (sheet_key(part.path), item.value): net.name
        for net in schematic.get_netlist() for part in net.sheets for item in part.items
    }


def nets_of_symbols(schematic: Any, names: Optional[Mapping[Tuple[SheetKey, str], str]] = None) -> Dict[Tuple[SheetKey, str, str, str], str]:
    """Return the net of every pin, by the sheet and id of its symbol, the reference and the number of the pin."""
    names = _net_names(schematic) if names is None else names
    nets = {}
    for symbol in schematic.get_symbols():
        key = sheet_key(symbol.path)
        for pin in symbol.definition.pins:
            if (name := names.get((key, pin.id.value))) is not None:
                nets[key, symbol.id.value, symbol.reference, pin.number] = name
    return nets


def _pin_nets(schematic: Any, names: Mapping[Tuple[SheetKey, str], str]) -> PinNets:
    return {(reference, number): net for (_, _, reference, number), net in nets_of_symbols(schematic, names).items()}


def pin_nets(schematic: Any) -> PinNets:
    """Return the net of every pin, by reference and pin number."""
    return _pin_nets(schematic, _net_names(schematic))


def joined_nets(before: PinNets, after: PinNets) -> List[Tuple[str, ...]]:
    """Return the nets that were separate before and are one net now."""
    pins_of: Dict[str, List[PinKey]] = defaultdict(list)
    sizes: Dict[str, int] = defaultdict(int)
    for pin, net in before.items():
        pins_of[net].append(pin)
    for net in after.values():
        sizes[net] += 1
    joined: Dict[str, Set[str]] = defaultdict(set)
    for old, pins in pins_of.items():
        # A net with a single pin is just that pin being connected.
        if len(pins) > 1 and (left := [after[pin] for pin in pins if pin in after]):
            # A pin that went to another net takes nothing with it: a net is where most of its pins are.
            joined[max(left, key=lambda net: (left.count(net), net == old, -sizes[net]))].add(old)
    return sorted(tuple(sorted(old)) for old in joined.values() if len(old) > 1)


def read_nets(schematic: Any) -> Nets:
    names = _net_names(schematic)
    labels: Dict[Tuple[SheetKey, str], LabelLook] = {}
    ranks: Dict[Tuple[SheetKey, str], Tuple[bool, bool]] = {}
    for sheet in schematic.iter_sheets():
        key = sheet_key(sheet)
        for label in schematic.for_sheet(sheet).get_labels():
            kind, name = _LABELS.get(type(label).__name__), names.get((key, label.id.value))
            if not kind or not name:
                continue
            # A net may have several names.  One that leads out of the sheet comes first, then the one KiCad uses for it.
            rank = kind != "local", label.text.value == short(name)
            if (key, name) not in labels or rank > ranks[key, name]:
                labels[key, name], ranks[key, name] = (label.text.value, kind, getattr(label, "shape", 0)), rank
    return Nets(_pin_nets(schematic, names), labels)


def short(net: str) -> str:
    """Return the name of a net as its label says it, without the sheet."""
    return net.rsplit("/", 1)[-1] if net.startswith("/") else net


def _in_order(pins: Iterable[PinKey]) -> List[PinKey]:
    return sorted(pins, key=lambda pin: (*reference_key(pin[0]), reference_key(pin[1])))


def _said(pins: Iterable[PinKey]) -> str:
    shown = [".".join(pin) for pin in _in_order(pins) if not pin[0].startswith("#")]
    return ", ".join(shown[:8]) + (f" and {len(shown) - 8} more" if len(shown) > 8 else "")


def changed_connections(before: PinNets, after: PinNets, moved: Mapping[PinKey, PinKey], off: Collection[PinKey] = ()) -> str:
    """Say which pins are not connected to the same pins as before, ``""`` when all are.

    *moved* has the pins that got another name.  Those in *off* do not count.
    """
    known = {pin: moved.get(pin, pin) for pin in before if pin not in off and moved.get(pin, pin) in after}
    was: Dict[str, Set[PinKey]] = defaultdict(set)
    now: Dict[str, Set[PinKey]] = defaultdict(set)
    for old, new in known.items():
        was[before[old]].add(new)
        now[after[new]].add(new)
    groups, now_groups = (sorted((frozenset(pins) for pins in nets.values()), key=_in_order) for nets in (was, now))
    for wholes, parts, said in (
        (now_groups, groups, "would be joined with"), (groups, now_groups, "would lose the connection to"),
    ):
        for whole in wholes:
            for part in parts:
                if part < whole and _said(part) and _said(whole - part):
                    return f"{_said(part)} {said} {_said(whole - part)}"
    return ""


# ------------------------------------------------------------- exchanging parts


def _plain(name: str) -> str:
    name = re.sub(r"[~{}\s]", "", name).upper()
    return _SAME_PIN.get(name, name)


def match_pins(old: Sequence[Pin], new: Sequence[Pin]) -> Dict[str, str]:
    """Return which pin of the *old* symbol each pin of the *new* one stands for, by number.

    Pins go by their names.  Numbers only decide where neither symbol has
    names, as with resistors and headers, or among pins with the same name.
    """
    names = {pin.number: _plain(pin.name) for pin in old}
    no_names = all(_NO_NAME.fullmatch(_plain(pin.name)) for pin in (*old, *new))
    found: Dict[str, str] = {}
    left = []
    for pin in new:
        name = _plain(pin.name)
        both = _NO_NAME.fullmatch(name) and _NO_NAME.fullmatch(names.get(pin.number, "?"))
        if pin.number in names and (no_names or both or names[pin.number] == name):
            found[pin.number] = pin.number
        elif not _NO_NAME.fullmatch(name):
            left.append((pin.number, name))
    for number, name in left:
        same = [other for other, its_name in names.items() if its_name == name]
        free = [other for other in same if other not in found.values()]
        if free or same and _SHARED.fullmatch(name):
            found[number] = (free or same)[0]
    return found


def _by_number(pins: Iterable[Pin]) -> List[Pin]:
    """Return *pins* in order.  KiCad gives them in another one each time."""
    return sorted(pins, key=lambda pin: reference_key(pin.number))


def _ways(symbol: Any) -> List[Tuple[int, str]]:
    """Return the ways to turn and mirror a symbol, first the one it has."""
    transform = symbol.transform
    mirror = "x" if transform.mirror_x else "y" if transform.mirror_y else ""
    return [(max(transform.orientation - 1, 0), mirror), *((turns, mirror) for mirror in ("", "x") for turns in range(4))]


def _spots(symbol: Any, pins: Sequence[Pin], way: Tuple[int, str]) -> Dict[str, Point]:
    """Return where *pins* of a library symbol are when it takes the place of *symbol*."""
    turns, mirror = way
    x, y = _xy(symbol.position)
    return {
        pin.number: (x + dx, y + dy) for pin in pins
        for dx, dy in [turned(pin.position, turns, mirror == "x", mirror == "y")]
    }


class Rewiring:
    """The edits of :class:`~.schematic_edits.SchematicEditor` that change connections."""

    # Given by SchematicEditor.
    _schematic: Any
    _sheets: Dict[str, Any]
    symbols: List[Any]
    notes: List[str]
    asides: List[str]
    _from_symbols: Any
    #: Names that KiAssist gave to nets which had none.
    own_names: List[str]
    #: What was connected before the first edit, where one of them names a net.
    _first: Optional[Nets]
    _taken_off: Set[PinKey]
    _elsewhere: Dict[Tuple[str, str], str]
    _added: List[Tuple[str, str]]
    _turned: Set[str]
    #: The old references of parts that were exchanged or renamed, with the old pin by the new one that took its place.
    _exchanged: List[Tuple[Set[str], Dict[PinKey, PinKey]]]

    def with_new_pins(self, nets: PinNets) -> PinNets:
        """Return the *nets* from before the edits, with the pins that exchanged and renamed parts have now."""
        for references, pins in self._exchanged:
            taken = {new: nets[old] for new, old in pins.items() if old in nets}
            nets = {**{pin: net for pin, net in nets.items() if pin[0] not in references}, **taken}
        return nets

    # ------------------------------------------------------------- reading

    def _nets(self) -> Nets:
        return read_nets(self._schematic)

    def _places(self) -> Dict[PinKey, Tuple[str, Pin]]:
        """Return the sheet and the place of every pin."""
        return self._from_symbols("places", lambda: {
            (symbol.reference, pin.number): (self._sheet_of(symbol), pin)
            for symbol in self.symbols for pin in symbol_pins(symbol) if pin.active
        })

    def _wiring(self, sheet: str, kept: Iterable[Anchor] = ()) -> Wiring:
        view, power = self._view(sheet), power_types()
        anchors: List[Anchor] = list(kept)
        for symbol in self.symbols:
            if self._sheet_of(symbol) != sheet:
                continue
            is_power = symbol.definition.type in power
            for pin in symbol_pins(symbol):
                if pin.active:
                    name = symbol.value if is_power else f"{symbol.reference}.{pin.number}"
                    anchors.append(Anchor(symbol.id.value, pin.position, "power" if is_power else "pin", name))
        for label in view.get_labels():
            text = getattr(getattr(label, "text", None), "value", "") if type(label).__name__ in _LABELS else ""
            anchors.append(Anchor(label.id.value, _xy(label.position), "label", text))
        for mark in view.get_no_connects():
            anchors.append(Anchor(mark.id.value, _xy(mark.position), "no_connect"))
        for box in view.get_sheet_symbols():
            anchors += [Anchor(pin.id.value, _xy(pin.position), "fixed") for pin in box.pins]
        for entry in view.get_bus_entries():
            x, y = _xy(entry.position)
            anchors += [Anchor(entry.id.value, point, "fixed") for point in ((x, y), (x + entry.size.x, y + entry.size.y))]
        wires = {
            line.id.value: (_xy(line.start), _xy(line.end)) for line in view.get_lines() if line.type == 1  # SLT_WIRE
        }
        return Wiring(wires, anchors, {j.id.value: _xy(j.position) for j in view.get_junctions()})

    def _make(self, sheet: str, wiring: Wiring, spared: str = "") -> None:
        """Change the sheet as *wiring* has it, but leave the item *spared* there."""
        from kipy.proto.common.types import KIID

        ids = [KIID(value=name) for name in wiring.removed if name != spared]
        if ids:
            self._view(sheet).remove_items_by_id(ids)
            self._symbols = None
        if wiring.added:
            self._add_wires(sheet, wiring.added)

    def _unmark(self, sheet: str, pin: Pin) -> None:
        """Remove the no-connect mark at a pin that gets connected."""
        view = self._view(sheet)
        marks = [mark for mark in view.get_no_connects() if _xy(mark.position) == pin.position]
        if marks:
            view.remove_items(marks)

    # ---------------------------------------------------------- taking off

    def _disconnect(self, pins: Sequence[str]) -> str:
        if isinstance(pins, str) or not pins:
            raise EditError('pins must be a list, for example ["U1.7"].')
        found = [self._pin(name) for name in pins]
        before = self._nets()
        off: Set[PinKey] = set()
        loose, along = [], []
        for name, (symbol, pin) in zip(pins, found):
            sheet = self._sheet_of(symbol)
            wiring = self._wiring(sheet)
            here = wiring.at(pin.position)
            own = symbol.id.value if hasattr(symbol, "reference") else pin.id
            # Off already, with the same pin where the sheet is used again.
            gone = (getattr(symbol, "reference", ""), pin.number) in self._taken_off | self._with_uses(off)
            if others := [a.name for a in here if a.kind == "pin" and a.id != own]:
                raise EditError(
                    f"{self._shown(name)} touches {', '.join(others)} without a wire between them. "
                    "Move one of the parts first, with move_symbol."
                )
            if hasattr(symbol, "reference"):
                same = [p for p in symbol_pins(symbol) if p.active and p.position == pin.position]
                off |= {(symbol.reference, p.number) for p in same}
                along += [f"{symbol.reference}.{p.number}" for p in same if p.number != pin.number]
            if not wiring.has_wire(pin.position) and not any(a.kind in ("label", "power") for a in here):
                if not gone:
                    loose.append(self._shown(name))
                continue
            wiring.take_off(pin.position)
            self._make(sheet, wiring)
        if along := sorted(set(along) - {self._shown(name) for name in pins}):
            self.notes.append(f"{', '.join(along)} came off too, being at the same place.")
        if loose:
            self.notes.append(f"{', '.join(loose)} had no connection.")
        off = self._with_uses(off)
        self._hold_together(before, off)
        self._taken_off |= off
        after = self._nets().pins
        for pin in off:
            if left := [p for p, net in after.items() if net == after.get(pin) and p not in off]:
                raise EditError(
                    f"{'.'.join(pin)} is still connected to {_said(left) or after[pin]}. "
                    "KiCad connects hidden supply pins by their name."
                )
        self._no_other_change(before, off=off)
        return f"Take {', '.join(map(self._shown, pins))} off {'its net' if len(pins) == 1 else 'their nets'}"

    def _hold_together(self, before: Nets, off: Collection[PinKey]) -> None:
        """Connect again what was only connected through the pins in *off*, and give nets their names back."""
        now = pin_nets(self._schematic)
        for net in sorted({before.pins[pin] for pin in off if pin in before.pins}):
            rest: Dict[str, List[PinKey]] = defaultdict(list)
            for pin, name in before.pins.items():
                if name == net and pin not in off and pin in now:
                    rest[now[pin]].append(pin)
            groups = sorted(rest.values(), key=len, reverse=True)
            # The net goes on with the part that has its name.  An unnamed one, or one that lost it, does with its largest part.
            named = [pins for name, pins in rest.items() if is_named(name)] if is_named(net) else []
            whole = rest.get(net) or max(named or groups, key=len, default=[])
            places = self._places()
            spots = [places[pin][1].position for pin in off if pin in places and before.pins.get(pin) == net]
            for pins in groups:
                loose = [pin for pin in pins if pin not in whole and pin in places and not pin[0].startswith("#")]
                if loose:
                    near = min(loose, key=lambda pin: min((_far(places[pin][1], spot) for spot in spots), default=0))
                    self._attach(near, net, whole, before)
                    whole = [*whole, *pins]
                    # A sheet that is used twice is mended in both places at once.
                    now = pin_nets(self._schematic)

    def _no_other_change(self, before: Nets, moved: Optional[Mapping[PinKey, PinKey]] = None, off: Collection[PinKey] = ()) -> None:
        if said := changed_connections(before.pins, self._nets().pins, moved or {}, off):
            raise EditError(f"That would change more than it should: {said}. Use another place, or connect by net name.")

    # --------------------------------------------------------- putting back

    def _attach(self, pin: PinKey, net: str, others: Sequence[PinKey], before: Nets, wired: Collection[PinKey] = ()) -> None:
        """Connect *pin* to *net*, which *others* are on."""
        places = self._places()
        sheet, place = places[pin]
        self._unmark(sheet, place)
        named, near = is_named(net), sorted(
            (p for p in others if p in places and places[p][0] == sheet and (p in wired or not is_named(net))),
            key=lambda p: _far(places[p][1], place.position),
        )
        # A supply gets its symbol, any other named net a label where no short wire will do.
        for clean in () if named and self._power_symbol(net) else (True,) if named else (True, False):
            for other in near[:3]:
                try:
                    self._wire_pins(sheet, place, places[other][1], clean=clean)
                    return
                except EditError:
                    continue
        if named:
            self._name_here(sheet, place, net, before)
            return
        if not near:
            raise EditError(f"There is no simple wire from {'.'.join(pin)} to {_said(others)}. Give the net a name first, with connect.")
        self._name_both(sheet, net, place, places[near[0]][1])

    def _name_both(self, sheet: str, net: str, a: Pin, b: Pin) -> None:
        """Connect two pins on *net*, which has no name here, by a label at each."""
        name = self._own_name(net)
        for end in (a, b):
            self._label_pin(sheet, name, end)
        self.own_names.append(name)
        self.asides.append(f"No simple wire was free, so the net of {'.'.join(self._pin_key(a))} now has the label {name}.")

    def _wire_or_name(self, sheet: str, a: Pin, b: Pin) -> None:
        """Connect two pins on a sheet by a wire, or by the name of their net where one would run through a part."""
        try:
            self._wire_pins(sheet, a, b, clean=True)
            return
        except EditError:
            pass
        before = self._nets()
        keys = {self._pin_key(pin): pin for pin in (a, b)}
        nets = {key: net for key in keys if (net := before.pins.get(key, "")) and not net.startswith("unconnected-")}
        named = [key for key, net in nets.items() if is_named(net)]
        if len(named) > 1:
            self._wire_pins(sheet, a, b)
        elif named:
            other = next(pin for key, pin in keys.items() if key != named[0])
            self._name_here(sheet, other, nets[named[0]], before)
        else:
            first = next(iter(keys))
            self._name_both(sheet, next(iter(nets.values()), f"Net-({first[0]}-Pad{first[1]})"), a, b)

    def _own_name(self, net: str) -> str:
        found = re.fullmatch(r"(?:Net|unconnected)-\((.+)\)", net)
        # The name of a pin says more than its number.
        wanted = re.sub(r"(?<=\w)-Pad\w+$", "", found[1]) if found and re.search(r"-.+-Pad\w+$", found[1]) else found[1] if found else short(net)
        wanted = re.sub(r"-Pad(?=\w+$)", "_", wanted)
        # The inputs of an amplifier have no better names.
        wanted = re.sub(r"-([+-])$", lambda sign: "_P" if sign[1] == "+" else "_N", wanted)
        wanted = re.sub(r"[^\w+]+", "_", wanted).strip("_")
        taken = {short(name) for name in self._nets().pins.values() if name != net}
        name, number = wanted, 2
        while name in taken:
            name, number = f"{wanted}_{number}", number + 1
        return name

    def _name_here(self, sheet: str, pin: Pin, net: str, before: Nets) -> None:
        """Give the net at *pin* the name that *net* had on this sheet."""
        look = before.labels.get((sheet_key(self._sheets[sheet]), net))
        if look is None or self._power_symbol(net):
            self._name_net(sheet, pin, net)
            return
        text, kind, shape = look
        if kind == "hierarchical" and any(
            type(label).__name__ == "HierarchicalLabel" and label.text.value == text for label in self._view(sheet).get_labels()
        ):
            kind = "local"
        shapes = {number: name for name, number in SHAPES.items()}
        self._label_pin(sheet, text, pin, kind, shapes.get(shape, "passive"))

    # ------------------------------------------------------ joining a net

    def _label_here(self, sheet: str, net: str) -> Tuple[str, Optional[Nets]]:
        """Return the whole name of *net*, and the nets as they are or were when a label on *sheet* leads to it in them.

        A net goes by the name it has on the uppermost sheet, and may have
        another one here.  An edit before this one may have removed the label.
        """
        here, now = sheet_key(self._sheets[sheet]), self._nets()
        names = net, f"{sheet}{short(net)}"
        for nets in filter(None, (now, self._first)):
            close = [name for (where, name) in nets.labels if where == here and short(name) == short(net)]
            for name in (*names, *(close if len(close) == 1 else ())):
                if (here, name) in nets.labels:
                    return name, nets
        there = {*now.pins.values(), *(name for _, name in now.labels)}
        return next((name for name in names if name in there), ""), None

    def _join_net(self, sheet: str, pin: Pin, net: str) -> None:
        """Connect *pin* to *net*, by whatever leads to that net on this sheet."""
        if self._power_symbol(net):
            self._name_net(sheet, pin, net)
            return
        if not is_named(net):
            others = [other for other in self._unnamed(sheet, net) if other.id != pin.id or other.position != pin.position]
            if others:
                self._lead_to(sheet, pin, others, net)
            return
        name, nets = self._label_here(sheet, net)
        if nets:
            self._name_here(sheet, pin, name, nets)
        elif not name or self._label_kind(short(net)) == "global" or self._missing_label(sheet, short(net)):
            self._name_net(sheet, pin, net)
        elif others := self._ends_here(sheet, name):
            self._lead_to(sheet, pin, others, name)
        elif net.startswith("/"):
            raise EditError(
                f"The net {name} does not lead to the sheet {sheet}, and a label there would make another net of that name. "
                f"Lead it in first: a hierarchical label on {sheet}, then add_sheet_pins."
            )
        else:
            self._name_net(sheet, pin, net)

    def _ends_here(self, sheet: str, net: str) -> List[Pin]:
        """Return the pins of parts and of sheets on *sheet* that are on *net*."""
        places, names = self._places(), _net_names(self._schematic)
        here = sheet_key(self._sheets[sheet])
        found = [places[pin][1] for pin, name in self._nets().pins.items() if name == net and pin in places and places[pin][0] == sheet]
        return found + [pin for pin in self._pins_of_sheets(sheet) if names.get((here, pin.id)) == net]

    def _unnamed(self, sheet: str, net: str) -> List[Pin]:
        """Return the pins on *sheet* of a net that KiCad gave its name, also when an edit before this one took it that name."""
        now, places = self._nets().pins, self._places()
        pins = [pin for pin, name in now.items() if name == net]
        if not pins and self._first:
            left: Dict[str, List[PinKey]] = defaultdict(list)
            for pin, name in self._first.pins.items():
                if name == net and pin in now and pin not in self._taken_off:
                    left[now[pin]].append(pin)
            pins = max(left.values(), key=len, default=[])
        if not pins:
            raise EditError(
                f"There is no net {net!r}. KiCad gives a net without a label such a name after one of its pins, and it changes with them. "
                "Connect to a pin of the net instead, with two pins and no net."
            )
        here = [places[pin][1] for pin in _in_order(pins) if pin in places and places[pin][0] == sheet]
        if not here:
            other = next((places[pin][0] for pin in pins if pin in places), "another sheet")
            raise EditError(f"The net {net} is on {other} and has no name that leads to {sheet}. Give it one there first, with rename_net.")
        for pin in here if net.startswith("unconnected-") else ():
            self._unmark(sheet, pin)
        return here

    def _lead_to(self, sheet: str, pin: Pin, others: Sequence[Pin], net: str) -> None:
        """Connect *pin* to *net*, which *others* on this sheet are on without a label, by a wire or by a name for both."""
        near = sorted(others, key=lambda other: _far(other, pin.position))
        now = self._nets().pins
        on = now.get(self._pin_key(near[0])) or net
        for other in near[:3]:
            try:
                self._wire_pins(sheet, pin, other, clean=True, net=on)
                return
            except EditError:
                continue
        self._name_both(sheet, net, near[0], pin)

    def _name_for_new_parts(self, sheet: str, net: str) -> str:
        """Return the name by which new parts on *sheet* reach *net*.  Where it has none there, it gets one."""
        if self._power_symbol(net):
            return net
        if is_named(net):
            name, nets = self._label_here(sheet, net)
            if nets:
                return nets.labels[sheet_key(self._sheets[sheet]), name][0]
            if not name or self._label_kind(short(net)) == "global" or not (others := self._ends_here(sheet, name)):
                return short(net)
        else:
            others = self._unnamed(sheet, net)
            now = self._nets().pins.get(self._pin_key(others[0]), "")
            if is_named(now):  # by an edit before this one
                return self._name_for_new_parts(sheet, now)
        name = self._own_name(net)
        self._label_pin(sheet, name, others[0])
        self.own_names.append(name)
        return name

    # --------------------------------------------------------- whole parts

    def _links(self, symbol: Any, before: Nets) -> Dict[str, _Link]:
        """Return what each connected pin of a placed symbol leads to, by its number."""
        wiring, links = self._wiring(self._sheet_of(symbol)), {}
        for pin in symbol_pins(symbol):
            if not pin.active:
                continue
            here = wiring.at(pin.position)
            wired = {
                (part, number) for anchor in wiring.reach(pin.position) if anchor.kind == "pin"
                for part, _, number in [anchor.name.rpartition(".")]
            } - {(symbol.reference, pin.number)}
            marked = any(anchor.kind == "no_connect" for anchor in here)
            net = before.pins.get((symbol.reference, pin.number), "")
            if marked or wired or is_named(net) and (wiring.has_wire(pin.position) or any(a.kind != "pin" for a in here)):
                links[pin.number] = _Link(net, wired, marked and not wired and not is_named(net))
        return links

    def _pull_out(self, symbols: Sequence[Any], *, stay: bool = False, kept: Collection[str] = ()) -> None:
        """Take what only led to the pins of placed *symbols* off the sheet, and the symbols unless they *stay*.

        The wires to the pins with the numbers in *kept* are left alone.
        """
        for symbol in symbols:
            sheet = self._sheet_of(symbol)
            pins = [pin for pin in symbol_pins(symbol) if pin.active]
            spots = {pin.position for pin in pins if pin.number in kept}
            wiring = self._wiring(sheet, [Anchor("", spot, "pin") for spot in spots])
            wiring.leave([symbol.id.value], [pin.position for pin in pins if pin.position not in spots])
            self._make(sheet, wiring, symbol.id.value)
            if not stay:
                self._view(sheet).remove_items(symbol)
            self._symbols = None

    def _put_back(self, links: Mapping[PinKey, Tuple[PinKey, _Link]], before: Nets) -> None:
        """Connect pins of a part again.

        *links* has, by the pin as it is now, the pin it was and what that was connected to.
        """
        moved = {old: new for new, (old, _) in links.items()}
        done: List[PinKey] = []
        now = pin_nets(self._schematic)
        for pin in _in_order(links):
            _, link = links[pin]
            others = [p for p, net in before.pins.items() if net == link.net and p not in moved]
            others += [p for p in done if links[p][1].net == link.net]
            others = [p for p in others if p in now]
            done.append(pin)
            if link.marked:
                self._mark(pin)
            elif any(now.get(p) == now.get(pin) for p in others) or not others and now.get(pin) == link.net:
                continue
            elif others or is_named(link.net):
                self._attach(pin, link.net, others, before, {moved.get(p, p) for p in link.wired})
                # What hung together with the pin is on the net too.  To ask KiCad after each pin takes long on a large sheet.
                was, name = now.get(pin), now[others[0]] if others else link.net
                now.update({p: name for p, net in now.items() if net == was} if was else {})
                now[pin] = name

    def _mark(self, pin: PinKey) -> None:
        sheet, place = self._places()[pin]
        if not any(_xy(mark.position) == place.position for mark in self._view(sheet).get_no_connects()):
            self._add_no_connect([".".join(pin)])

    def _replace_symbol(
        self, reference: str, lib_id: str, value: Optional[str] = None, footprint: Optional[str] = None,
        fields: Optional[Dict[str, str]] = None, pins: Optional[Dict[str, str]] = None,
    ) -> str:
        units, definition = self._find(reference), self._library_symbol(lib_id)
        reference, look = units[0].reference, units[0]
        if max(len(units), *(unit.unit for unit in units)) > max(definition.unit_count, 1):
            raise EditError(f"{lib_id} has {definition.unit_count} units, but {len(units)} of {reference} are placed.")
        before = self._nets()
        links = {number: link for unit in units for number, link in self._links(unit, before).items()}
        old_pins = _by_number(pin for unit in units for pin in symbol_pins(unit) if pin.active)
        new_pins = {unit.unit: _by_number(definition_pins(definition, unit.unit)) for unit in units}
        every = [pin for group in new_pins.values() for pin in group]
        takes = self._take_over(reference, lib_id, old_pins, every, links, pins or {})
        same = len(old_pins) == len(every) == len(takes) and all(new == old for new, old in takes.items())

        # What the old part has that still holds for the new one.
        standard = definition.reference_field.text.value.rstrip("?") in _NAMED_BY_VALUE
        if value is None and not standard and look.value not in (look.definition.id.name, look.definition.value_field.text.value):
            value = look.value
        if footprint is None:
            footprint = same and look.footprint_field.text.value or definition.footprint_field.text.value
        if lost := [f.name for f in look.user_fields if f.text.value and f.name not in (fields or {})]:
            self.notes.append(f"The fields {', '.join(lost)} of the old {reference} are gone, as they were about that part.")

        # The symbol is turned so that its pins come to where the old ones were, if that is possible.
        spots = {pin.number: pin.position for pin in old_pins if pin.number in links}
        plan, kept = [], set()
        for unit in units:
            own = new_pins[unit.unit]
            wanted = {pin.number: spots[takes[pin.number]] for pin in own if takes.get(pin.number) in spots}
            way = next((w for w in _ways(unit) if wanted.items() <= _spots(unit, own, w).items()), _ways(unit)[0])
            area, sheet = turned_box(drawing_box(definition, unit.unit), way[0]), self._sheet_of(unit)
            fits = not self._covers_more(unit, area.moved(*_xy(unit.position)))
            if fits:
                kept |= {takes[number] for number, spot in _spots(unit, own, way).items() if wanted.get(number) == spot}
            plan.append((unit, way, sheet, None if fits else area))
        elsewhere = {self._sheet_of(use): use.reference for unit in units for use in self._uses().get(unit.id.value, ())}
        self._elsewhere.update({(reference, where): name for where, name in elsewhere.items()})
        self._pull_out(units, kept=kept)
        for unit, (turns, mirror), sheet, area in plan:
            position = _xy(unit.position) if area is None else self._free_place(sheet, unit, area)
            symbol = self._place(sheet, lib_id, position, turns, unit.unit, reference)
            if mirror:
                set_mirror(symbol, mirror)
            set_fields(symbol, value=value, footprint=footprint, fields=fields, dnp=look.attributes.do_not_populate or None)
            self._update(sheet, [symbol])
            self._added.append((sheet, symbol.id.value))
            self._join_wires(sheet, [pin.position for pin in symbol_pins(symbol) if pin.active])

        back = {(reference, new): ((reference, old), links[old]) for new, old in takes.items() if old in links}
        self._put_back(back, before)
        moved = {old: new for new, (old, _) in back.items()}
        off = {(reference, pin.number) for pin in old_pins} - set(moved)
        for other in {*elsewhere.values()} - {reference}:
            moved.update({(other, old): (other, new) for (part, old), (_, new) in list(moved.items()) if part == reference})
            off |= {(other, number) for part, number in off if part == reference}
        self._exchanged.append(({reference, *(part for part, _ in moved)}, {new: old for old, new in moved.items()}))
        self._hold_together(before, off)
        self._no_other_change(before, moved, off)
        if not footprint:
            self.notes.append(f"{reference} has no footprint yet.")
        return f"Replace {reference} by {lib_id}" + (f" ({value})" if value else "")

    @staticmethod
    def _take_over(
        reference: str, lib_id: str, old: Sequence[Pin], new: Sequence[Pin], links: Mapping[str, _Link], given: Mapping[str, str],
    ) -> Dict[str, str]:
        """Return the old pin that each new one takes the place of, and make sure that no connection is left over."""
        takes = match_pins(old, new)
        for was, now in given.items():
            number, target = old[pick_pin(old, reference, str(was))].number, new[pick_pin(new, lib_id, str(now))].number
            takes = {n: o for n, o in takes.items() if o != number}
            takes[target] = number
        # One new pin can stand for several old ones, as when there were two for ground.
        covered = {links[number].net for number in takes.values() if number in links}
        for pin in old:
            if pin.number in takes.values() or pin.number not in links or links[pin.number].marked or links[pin.number].net in covered:
                continue
            free = ", ".join(f"{p.number} ({p.name})" for p in new if p.number not in takes)
            raise EditError(
                f"{reference}.{pin.number} ({pin.name or '~'}) is on {links[pin.number].net}, and it is not clear which pin of {lib_id} "
                f"takes its place. Say it with pins, for example {{\"{pin.number}\": \"...\"}}, or take the pin off its net "
                f"with disconnect first. Free pins of the new part: {free or 'none'}."
            )
        return takes

    def _covers_more(self, unit: Any, area: Box) -> bool:
        """True when a symbol of the size *area* would lie on a part that placed *unit* leaves free."""
        sheet, old = self._sheet_of(unit), symbol_box(unit)
        boxes = [symbol_box(s) for s in self.symbols if s.reference != unit.reference and self._sheet_of(s) == sheet]
        return any(area.overlaps(box) and not old.overlaps(box) for box in boxes)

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
        symbol, sheet = units[0], self._sheet_of(units[0])
        before = self._nets()
        links = self._links(symbol, before) if symbol.definition.type not in power_types() else {}
        if links:
            self._pull_out([symbol], stay=True)
        if x is not None or y is not None:
            target = (
                snap(x * MM) if x is not None else symbol.position.x,
                snap(y * MM) if y is not None else symbol.position.y,
            )
            dx, dy = target[0] - symbol.position.x, target[1] - symbol.position.y
            shift(symbol, dx, dy)
            symbol.position = Vector2.from_xy(*target)
        if rotation is not None:
            transform = symbol.transform
            transform.orientation = quarter_turns(rotation) + 1
            symbol.transform = transform
        if mirror is not None:
            set_mirror(symbol, mirror)
        wanted = _xy(symbol.position)
        if symbol.definition.type not in power_types():
            self._step_aside(sheet, symbol)
        self._update(sheet, [symbol])
        self._added.append((sheet, symbol.id.value))
        if rotation is not None or mirror is not None:
            self._turned.add(symbol.id.value)
        self._join_wires(sheet, [pin.position for pin in symbol_pins(symbol) if pin.active])
        if links:
            back = {(symbol.reference, n): ((symbol.reference, n), link) for n, link in links.items()}
            self._put_back(back, before)
            self._hold_together(before, back)  # a name can have been drawn where the part was
        if symbol.definition.type not in power_types():
            self._no_other_change(before)
        aside = f", as its pins would touch something at {mm(wanted[0])}, {mm(wanted[1])}" if wanted != _xy(symbol.position) else ""
        return f"Move {reference} to {mm(symbol.position.x)}, {mm(symbol.position.y)}{aside}"

    def _step_aside(self, sheet: str, symbol: Any) -> None:
        """Move *symbol* on to the closest place where no pin of it lies on a wire, a label or a pin of others."""
        from kipy.geometry import Vector2

        pins = [pin.position for pin in symbol_pins(symbol) if pin.active]
        if self._is_free(sheet, pins, symbol.id.value):
            return
        body, page = symbol_box(symbol), self._page(sheet)
        others = [symbol_box(other) for other in self.symbols if other.id.value != symbol.id.value and self._sheet_of(other) == sheet]
        steps = sorted(
            ((dx * GRID, dy * GRID) for dx in range(-12, 13) for dy in range(-12, 13) if dx or dy), key=lambda s: (s[0] ** 2 + s[1] ** 2, s),
        )
        for dx, dy in steps:
            area = body.moved(dx, dy)
            if page.contains(area) and not any(area.overlaps(box) for box in others) \
                    and self._is_free(sheet, [(x + dx, y + dy) for x, y in pins], symbol.id.value):
                shift(symbol, dx, dy)
                symbol.position = Vector2.from_xy(symbol.position.x + dx, symbol.position.y + dy)
                return

    def _move_to_sheet(self, references: Sequence[str], sheet: str) -> str:
        if isinstance(references, str) or not references:
            raise EditError('references must be a list, for example ["U1", "C1"].')
        parts = {symbol.id.value: symbol for reference in references for symbol in self._find(reference)}
        target, sources = self._sheet_name(sheet), {self._sheet_of(symbol) for symbol in parts.values()}
        if len(sources) > 1 or target in sources:
            raise EditError(
                f"These parts are on {' and '.join(sorted(sources))}. "
                + ("They are there already." if target in sources else "Move them sheet by sheet.")
            )
        source = sources.pop()
        if self._uses() and any(name in self._uses() for name in parts):
            raise EditError(
                f"The sheet {source} is used more than once, so these parts would be gone from its other uses. The user can move them in KiCad."
            )
        before, wiring = self._nets(), self._wiring(source)
        pins = {(symbol.reference, pin.number): pin for symbol in parts.values() for pin in symbol_pins(symbol) if pin.active}
        names = {net for pin, net in before.pins.items() if pin in pins}
        reached = {key: wiring.reach(pin.position) for key, pin in pins.items()}
        # What is drawn between these parts only goes along as it is.
        inside = {key for key, found in reached.items() if all(a.id in parts or not a.stays for a in found)}
        along = {name for key in inside for name in (*wiring.drawn(pins[key].position), *(a.id for a in reached[key]))} | set(parts)
        items = [item for item in self._view(source).get_items() if item.id.value in along]
        # Nets that go on outside.  Supplies and global labels need nothing for that.
        leaving = {net for pin, net in before.pins.items() if net in names and pin not in pins and not pin[0].startswith("#")}
        leaving |= {
            before.pins[key] for key, found in reached.items() if key in before.pins and any(a.kind == "fixed" for a in found)
        }
        crossing = {
            net: short(net) if is_named(net) else "" for net in sorted(leaving) if not (is_named(net) and self._reaches_all(net))
        }
        for net in [net for net, name in crossing.items() if not name]:
            crossing[net] = self._own_name(net)
            self.own_names.append(crossing[net])
        if crossing and target != f"{source}{target[len(source):].strip('/')}/":
            raise EditError(
                f"The nets {', '.join(crossing.values())} lead from these parts to others on {source}, and {target} is not a sheet "
                f"right below that one. Move them to a sheet below {source}, or give the nets global labels first."
            )

        self._view(source).remove_items(items)
        self._symbols = None
        rest = self._wiring(source)
        rest.leave((), [pins[key].position for key in pins if key not in inside])
        self._make(source, rest)
        self._hold_together(before, set(pins))
        dx, dy = self._free_area(target, _around(items), None)
        # The symbols come first, as KiCad makes one wire of two where no pin is.
        for symbol in (item for item in items if hasattr(item, "reference_field")):
            self._draw_again(target, symbol, dx, dy)
        self._view(target).create_items([_copy_at(item, dx, dy) for item in items if not hasattr(item, "reference_field")])
        places = self._places()
        for key in _in_order(set(pins) - inside):
            net = before.pins.get(key, "")
            if net in crossing:
                self._label_pin(target, crossing[net], places[key][1])
            elif is_named(net):
                self._name_net(target, places[key][1], net)
        self._lead_out(source, target, before, crossing)
        self._no_other_change(before)
        return f"Move {', '.join(dict.fromkeys(s.reference for s in parts.values()))} to the sheet {target}"

    def _draw_again(self, sheet: str, symbol: Any, dx: int, dy: int) -> None:
        """Put a symbol that was removed on another sheet, just as it was."""
        copy, lib_id = _copy_at(symbol, dx, dy), f"{symbol.definition.id.library}:{symbol.definition.id.name}"

        def shape(definition: Any) -> List[Tuple[str, str, Point]]:
            return sorted((pin.number, pin.name, pin.position) for pin in definition_pins(definition))

        try:
            as_in_library = shape(self._library_symbol(lib_id)) == shape(symbol.definition)
        except EditError:
            as_in_library = False
        if not as_in_library:
            self._view(sheet).create_items(copy)
        else:
            # KiCad does not take the drawing it sent for the one in the library, and then warns that they differ.
            turns = max(symbol.transform.orientation - 1, 0)
            placed = self._place(sheet, lib_id, _xy(copy.position), turns, symbol.unit, symbol.reference)
            copy.proto.id.CopyFrom(placed.proto.id)
            self._update(sheet, [copy])
        self._symbols = None

    def _reaches_all(self, net: str) -> bool:
        return bool(self._power_symbol(net)) or self._label_kind(net) == "global"

    def _lead_out(self, source: str, target: str, before: Nets, nets: Mapping[str, str]) -> None:
        """Connect *nets*, which have a local label on *target* now, with the sheet *source* above it."""
        view, there = self._view(target), []
        for name in nets.values():
            labels = [label for label in view.get_labels() if label.text.value == name]
            if any(type(label).__name__ == "HierarchicalLabel" for label in labels):
                there.append(name)
            elif labels:
                spin = labels[0].spin_style
                view.remove_items(labels[0])
                self._label(target, name, _xy(labels[0].position), "hierarchical", spin, "passive")
        if new := [name for name in nets.values() if name not in there]:
            self._add_sheet_pins(target, new)
        for net, name in nets.items():
            if name not in there:
                self._name_net(source, self._pin(f"{target}.{name}")[1], name)
            # A net that had no name before is not called so on this sheet yet.
            now, places = self._nets().pins, self._places()
            outside = [pin for pin, was in before.pins.items() if was == net and places.get(pin, ("",))[0] == source]
            if outside and not is_named(net) and short(now[outside[0]]) != name:
                place = places[_in_order(outside)[0]][1]
                self._label_pin(source, name, place)

    # --------------------------------------------------------------- names

    def _rename_net(self, net: str, to: str) -> str:
        to = short(str(to).strip())
        if not to:
            raise EditError("Give the new name with to.")
        before, contents = self._nets(), {found.name: found for found in self._schematic.get_netlist()}
        names = [name for name in contents if name == net] or [name for name in contents if short(name) == short(net)]
        if len(names) != 1:
            close = sorted(name for name in contents if is_named(name) and short(net).upper() in name.upper())[:10]
            hint = f" Give the whole name, one of {', '.join(names)}." if names else f" Similar: {', '.join(close)}." if close else ""
            raise EditError(f"There {'are several nets' if names else 'is no net'} {net!r}.{hint}")
        name = names[0]
        old = short(name)
        if old == to:
            raise EditError(f"The net is called {to} already.")
        used = {self._power_name(symbol) for symbol in self.symbols} | {look[0] for look in before.labels.values()}
        if to in used:
            raise EditError(f"There is already a net {to}, and one name makes one net. To join the two, use connect with the net {to}.")
        if not is_named(name):
            pins = _in_order(pin for pin, now in before.pins.items() if now == name and not pin[0].startswith("#"))
            sheet, place = self._places()[pins[0]]
            self._name_net(sheet, place, to)
            self._no_other_change(before)
            return f"Name the net of {_said(pins)} {to}"

        count, sheets = 0, {sheet_key(sheet): where for where, sheet in self._sheets.items()}
        files = [sheet.filename for sheet in self._sheets.values()]
        supply = self._power_symbol(to)
        for part in contents[name].sheets:
            sheet = sheets[sheet_key(part.path)]
            view, ids = self._view(sheet), {item.value for item in part.items}
            labels = [
                label for label in view.get_labels()
                if label.id.value in ids and type(label).__name__ in _LABELS and label.text.value == old
            ]
            powers = [s for s in self.symbols if self._sheet_of(s) == sheet and self._power_name(s) == old]
            boxes = [
                box for box in view.get_sheet_symbols()
                if any(pin.text.value == old and pin.id.value in ids for pin in box.pins)
            ]
            if not labels and not powers and not boxes:
                continue
            if files.count(self._sheets[sheet].filename) > 1:
                raise EditError(
                    f"The sheet {sheet} is used more than once, so another name there changes several nets. "
                    "The user can do that in KiCad."
                )
            for label in labels:
                text = label.text
                text.value = to
                label.text = text
            for box in boxes:
                pins = list(box.pins)
                for pin in pins:
                    if pin.text.value == old and pin.id.value in ids:
                        text = pin.text
                        text.value = to
                        pin.text = text
                box.pins = pins
            if labels or boxes:
                view.update_items([*labels, *boxes])
            for symbol in powers:
                old_kind = self._naming_pins(symbol)
                if old_kind or supply and supply != f"{symbol.definition.id.library}:{symbol.definition.id.name}":
                    # The name of an old one is part of its drawing, so it needs another symbol.
                    transform, reference = symbol.transform, symbol.reference
                    spot = symbol_pins(symbol)[0].position if old_kind else _xy(symbol.position)
                    view.remove_items(symbol)
                    self._place_power(sheet, to, spot, max(transform.orientation - 1, 0), reference)
                else:
                    set_text(symbol, "value_field", to)
                    self._update(sheet, [symbol])
            count += len(labels) + len(powers) + len(boxes)
        if not count:
            named = sorted({
                symbol.reference for symbol in self.symbols for pin in symbol.definition.pins if pin.name == old and not symbol.reference.startswith("#")
            }, key=reference_key)
            why = f"from a pin of {listed(named, 4)}, which is in the symbol itself" if named else "from something other than a label"
            raise EditError(f"{name} gets its name {why}. The user can change it in KiCad.")
        after = self._nets().pins
        if left := [
            pin for pin, now in before.pins.items()
            if now == name and short(after.get(pin, to)) != to and not pin[0].startswith("#")
        ]:
            raise EditError(self._bus_with(old) or f"{_said(left)} would still be on {after[left[0]]}, which has another name as well.")
        try:
            self._no_other_change(before)
        except EditError as exc:
            raise EditError(self._bus_with(old) or str(exc)) from None
        return f"Rename the net {old} to {to}"

    def _bus_with(self, net: str) -> str:
        """Say that *net* is one of the nets of a bus, ``""`` when it is not."""
        for sheet in self._sheets:
            for label in self._view(sheet).get_labels():
                text = getattr(getattr(label, "text", None), "value", "") if type(label).__name__ in _LABELS else ""
                prefix, opening, members = re.fullmatch(r"([^\[{]*)([\[{]?)(.*)", text).groups()
                if opening and (net.startswith(f"{prefix}.") if prefix and opening == "{" else net in members[:-1].split() or prefix and re.fullmatch(
                    re.escape(prefix) + r"\d+", net,
                )):
                    return (
                        f"The net {net} leads from sheet to sheet in the bus {text}, which has fixed names for its nets. "
                        "The user can change the names of the bus in KiCad."
                    )
        return ""

    def _power_name(self, symbol: Any) -> str:
        """Return the net a power symbol stands for, ``""`` for other parts and flags."""
        if symbol.definition.id.name == "PWR_FLAG":
            return ""
        if symbol.definition.type in power_types():
            return symbol.value
        return pins[0].name if (pins := self._naming_pins(symbol)) else ""

    @staticmethod
    def _naming_pins(symbol: Any) -> List[Any]:
        """Return the pin that names a net in a symbol from before KiCad 6, which knew no power symbols.

        Its name counts, whatever the value of the symbol says.
        """
        from kipy.proto.common.types import base_types_pb2 as types

        pins = list(symbol.definition.pins) if symbol.reference.startswith("#") else []
        is_supply = len(pins) == 1 and pins[0].electrical_type == types.ElectricalPinType.EPT_POWER_INPUT
        return pins if is_supply and symbol.definition.type not in power_types() else []


# ----------------------------------------------------------------- helpers


def _around(items: Sequence[Any]) -> Box:
    boxes = [box for item in items if (box := item_box(item)) is not None]
    return Box.around([corner for box in boxes for corner in ((box.left, box.top), (box.right, box.bottom))])


def _copy_at(item: Any, dx: int, dy: int) -> Any:
    """Return a copy of an item of a sheet that lies *dx* and *dy* further."""
    from kipy.geometry import Vector2

    copy = type(item)(item.proto)
    copy.proto.ClearField("id")
    if hasattr(copy, "start"):
        copy.start = Vector2.from_xy(copy.start.x + dx, copy.start.y + dy)
        copy.end = Vector2.from_xy(copy.end.x + dx, copy.end.y + dy)
        return copy
    if hasattr(copy, "reference_field"):
        shift(copy, dx, dy)
    copy.position = Vector2.from_xy(copy.position.x + dx, copy.position.y + dy)
    return copy


def _xy(place: Any) -> Tuple[int, int]:
    return place.x, place.y


def _far(pin: Pin, point: Tuple[int, int]) -> int:
    return abs(pin.position[0] - point[0]) + abs(pin.position[1] - point[1])
