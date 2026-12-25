"""Which capacitor each supply pin of an IC has on a board, and how far away it is.

The schematic only says that a supply has capacitors.  If one sits next to each
pin only the board shows, and asking for the surroundings of every pin takes
dozens of questions.  A board file has the names and kinds of the pins, so the
schematic is not needed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..kicad_parser.pcb import PCBBoard, PCBFootprint, PCBPad
from .circuit import Circuit, Part, Pin, reference_key
from .kinds import is_powered, is_reference, kind_of, listed, protects, shown, supply_pins
from .session import KiCadError

__all__ = ["circuit_of_board", "supply_pin_capacitors"]

#: Pins that are named one by one.  The others are counted.
_SHOWN = 60
_SHOWN_OF_A_NET = 6


@dataclass(frozen=True)
class _Served:
    """A supply pin, and the closest capacitor between its net and ground."""

    pin: Pin
    side: str
    capacitor: Optional[PCBFootprint] = None
    mm: float = math.inf

    def to_dict(self) -> Dict[str, Any]:
        found: Dict[str, Any] = {"pin": shown(self.pin), "mm": round(self.mm, 1)}
        if self.capacitor:
            found["capacitor"] = f"{self.capacitor.reference} {self.capacitor.value}".strip()
            if self.capacitor.side != self.side:
                found["capacitor"] += ", on the other side"
        return found


def circuit_of_board(board: PCBBoard) -> Circuit:
    """Return the parts of *board* with their pins and nets, as far as its file says."""
    parts = []
    for footprint in board.footprints:
        pins: Dict[str, Pin] = {}
        for pad in footprint.pads:
            if pad.number and pad.number not in pins:
                net = "" if pad.net.startswith("unconnected-(") else pad.net
                pins[pad.number] = Pin(footprint.reference, pad.number, pad.name, pad.kind or "passive", net)
        parts.append(Part(
            footprint.reference, footprint.value, footprint=footprint.name, pins=list(pins.values()), dnp=footprint.dnp,
            description=footprint.properties.get("Description", ""), fields=dict(footprint.properties),
        ))
    return Circuit(parts)


def supply_pin_capacitors(board: PCBBoard, references: Sequence[str] = (), limit: float = 3.0) -> Dict[str, Any]:
    """Say which supply pins have no capacitor within *limit* mm, from pad to pad.

    Args:
        references: Only these parts, with all of their pins.  Without, all ICs.
    """
    if limit <= 0:
        raise KiCadError("limit_mm has to be above 0.")
    circuit = circuit_of_board(board)
    if missing := [name for name in references if name not in circuit.parts]:
        raise KiCadError(f"There is no part {listed(missing)} on the board.")
    footprints = {footprint.reference: footprint for footprint in board.footprints}
    capacitors = _capacitors(circuit, footprints)
    served: Dict[Tuple[str, str], List[_Served]] = {}
    unknown = []
    for name in references or circuit.parts:
        part = circuit.parts[name]
        if not references and (part.dnp or not is_powered(part) or protects(part)):
            continue
        pins = [pin for pin in supply_pins(part) if not is_reference(circuit, pin.net)]
        if not pins:
            unknown.append(name)
        for pin in pins:
            served.setdefault((name, pin.net), []).append(_closest(pin, footprints[name], capacitors.get(pin.net, ())))

    groups = sorted(served.items(), key=lambda entry: (reference_key(entry[0][0]), entry[0][1]))
    far = [(key, late) for key, pins in groups if (late := [one for one in pins if one.mm > limit])]
    count, late = sum(map(len, served.values())), sum(len(pins) for _, pins in far)
    answer: Dict[str, Any] = {
        "supply_pins": count, "parts": len({name for name, _ in served}), "limit_mm": limit,
        "pins_without_a_close_capacitor": late,
    }
    bare = [(key, pins) for key, pins in far if pins[0].capacitor is None]
    if bare:
        answer["no_capacitor_to_ground"] = [
            {"part": _named(circuit, name), "net": net, "pins": listed([shown(one.pin) for one in pins], _SHOWN_OF_A_NET)}
            for (name, net), pins in bare
        ]
    # The net with the pin that is the worst off comes first.
    distant = sorted((entry for entry in far if entry[1][0].capacitor), key=lambda entry: -max(one.mm for one in entry[1]))
    room, shown_groups = _SHOWN, []
    for (name, net), pins in distant:
        if room <= 0:
            break
        worst = sorted(pins, key=lambda one: -one.mm)
        some = worst if references else worst[:min(room, _SHOWN_OF_A_NET)]
        entry: Dict[str, Any] = {"part": _named(circuit, name), "net": net, "pins": [one.to_dict() for one in some]}
        if rest := worst[len(some):]:
            entry["more"] = f"{len(rest)} more pins, {_range(rest)}"
        shown_groups.append(entry)
        room -= len(some)
    if shown_groups:
        answer["too_far"] = shown_groups
    if len(distant) > len(shown_groups):
        answer["not_shown"] = f"{len(distant) - len(shown_groups)} more nets of parts. Give references to see them."
    close = [(key, near) for key, pins in groups if (near := [one for one in pins if one.mm <= limit])]
    answer["close"] = [_close(name, net, pins) for (name, net), pins in close[:None if references else _SHOWN]]
    if len(close) > len(answer["close"]):
        answer["close"].append(f"and {len(close) - len(answer['close'])} more")
    if unknown:
        answer["no_supply_pin_known"] = listed(unknown, 20)
    answer["note"] = (
        "Measured from the middle of the pin's pad to the middle of the capacitor's pad on the same net. It does not see "
        "how the capacitor reaches ground. The datasheet says if one capacitor is enough for several pins."
    )
    return answer


def _named(circuit: Circuit, name: str) -> str:
    return f"{name} {circuit.parts[name].value}".strip()


def _capacitors(circuit: Circuit, footprints: Dict[str, PCBFootprint]) -> Dict[str, List[Tuple[PCBPad, PCBFootprint]]]:
    """Return the capacitors between each net and ground, with their pads on the net."""
    found: Dict[str, List[Tuple[PCBPad, PCBFootprint]]] = {}
    for part in circuit.parts.values():
        nets = part.nets()
        if part.dnp or kind_of(part) != "capacitor" or len(nets) != 2:
            continue
        for net, other in (nets, nets[::-1]):
            if is_reference(circuit, other) and not is_reference(circuit, net):
                footprint = footprints[part.reference]
                found.setdefault(net, []).extend((pad, footprint) for pad in footprint.pads if pad.net == net)
    return found


def _closest(pin: Pin, footprint: PCBFootprint, capacitors: Sequence[Tuple[PCBPad, PCBFootprint]]) -> _Served:
    # A large pad can be made of several with one number.
    pads = [pad for pad in footprint.pads if pad.number == pin.number]
    found = [
        (math.dist((own.position.x, own.position.y), (pad.position.x, pad.position.y)), number)
        for own in pads for number, (pad, _) in enumerate(capacitors)
    ]
    if not found:
        return _Served(pin, footprint.side)
    mm, number = min(found)
    return _Served(pin, footprint.side, capacitors[number][1], mm)


def _range(pins: Sequence[_Served]) -> str:
    low, high = min(one.mm for one in pins), max(one.mm for one in pins)
    return f"{low:.1f} mm" if high - low < 0.05 else f"{low:.1f} to {high:.1f} mm"


def _close(name: str, net: str, pins: Sequence[_Served]) -> str:
    """``U3 +3V3: 4 pins, 1.2 to 2.8 mm to C5, C6 and C7``"""
    names = list(dict.fromkeys(one.capacitor.reference for one in sorted(pins, key=lambda one: one.mm) if one.capacitor))
    return f"{name} {net}: {len(pins)} pin{'s' if len(pins) > 1 else ''}, {_range(pins)} to {listed(names, 6)}"
