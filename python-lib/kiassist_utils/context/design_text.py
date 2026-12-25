"""The parts and nets of a design as text for the model, also when it has thousands.

A list that is cut at the end shows the capacitors and leaves out the
processor.  So parts that say what a design does come first, equal small parts
share a line, and what does not fit is counted and never left out silently.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Dict, Iterable, List, Tuple

from ..kicad.circuit import Circuit, Part, Pin, reference_key
from ..kicad.kinds import is_rail, is_reference, kind_of
from ..kicad_parser.pcb import PCBBoard, PCBFootprint

__all__ = ["board_nets", "board_parts", "net_lines", "part_lines", "references"]

#: Parts that are many and say little about a design.
_SMALL = {
    "resistor": "resistors", "capacitor": "capacitors", "inductor": "inductors", "ferrite": "ferrites", "diode": "diodes",
    "led": "LEDs", "jumper": "jumpers", "testpoint": "test points", "mechanical": "holes and marks", "fuse": "fuses",
}
#: What KiCad's libraries say about parts of which the reference says the same.
_SAYS_NOTHING = re.compile(
    r"(resistor|(un)?polarized capacitor|capacitor|inductor|diode|light emitting diode|test point|ferrite bead|fuse|"
    r"mounting hole without connection)(, (small|us|european|international|two capacitors small) symbol)*", re.IGNORECASE,
)
_LONGEST_DESCRIPTION = 90
_PINS_OF_A_NET = 30


def references(names: Iterable[str]) -> str:
    """``C1, C2, C5 to C9``"""
    runs: List[List[Tuple[str, int, str]]] = []
    for name in sorted(names, key=reference_key):
        prefix, number = reference_key(name)
        if runs and runs[-1][-1][:2] == (prefix, number - 1):
            runs[-1].append((prefix, number, name))
        else:
            runs.append([(prefix, number, name)])
    shown = []
    for run in runs:
        shown += [f"{run[0][2]} to {run[-1][2]}"] if len(run) > 2 else [name for _, _, name in run]
    return ", ".join(shown)


def part_lines(circuit: Circuit, room: int) -> List[str]:
    """Return a table of the parts in about *room* characters: ICs, connectors and so on first."""
    sheets = len({part.sheet for part in circuit.parts.values()}) > 1
    large, small = [], []
    for part in circuit.parts.values():
        (small if kind_of(part) in _SMALL else large).append(part)

    def rows(parts: Iterable[Part], by_sheet: bool, named: bool = True) -> List[str]:
        groups: Dict[Tuple[str, ...], List[str]] = {}
        for part in parts:
            text = " ".join(part.description.split())
            text = "" if text == part.value or _SAYS_NOTHING.fullmatch(text) else text
            if len(text) > _LONGEST_DESCRIPTION:
                text = text[:_LONGEST_DESCRIPTION].rsplit(" ", 1)[0] + " …"
            dnp = " (not populated)" if part.dnp else ""
            key = (part.value + dnp, text, part.footprint.rpartition(":")[2], part.sheet if by_sheet else "")
            groups.setdefault(key if named else (*key, _SMALL[kind_of(part)]), []).append(part.reference)
        return [
            f"| {references(names) if named else f'{len(names)} {key[4]}'} | {key[0]} | {key[1]} | {key[2]} |"
            + (f" {key[3]} |" if sheets else "")
            for key, names in groups.items()
        ]

    head = [
        f"| Reference | Value | Description | Footprint |{' Sheet |' if sheets else ''}",
        f"|-----------|-------|-------------|-----------|{'-------|' if sheets else ''}",
    ]
    listed = head + rows(large, True)
    left = room - _length(listed)
    if left < 0:
        listed = _cut(listed, room)
        missing = len(head) + len(rows(large, True)) - len(listed)
        listed.append(f"\n*{missing} more lines of such parts did not fit. schematic_search finds them.*")
        left = room // 10
    if small:
        for by_sheet, named in ((True, True), (False, True), (False, False)):
            more = rows(small, by_sheet, named)
            if _length(more) <= left:
                return listed + more + ([] if by_sheet else ["\n*The sheets of small parts are left out.*"] if sheets else [])
        kinds = Counter(_SMALL[kind_of(part)] for part in small)
        listed.append(
            f"\n*Not listed: {', '.join(f'{number} {kind}' for kind, number in kinds.most_common())}. "
            "schematic_search finds them, design_bom lists them by value.*"
        )
    return listed


def net_lines(circuit: Circuit, room: int) -> List[str]:
    """Return the nets with their pins in about *room* characters: supplies and nets between ICs first when it is not enough."""
    large = {part.reference for part in circuit.parts.values() if kind_of(part) not in _SMALL}

    def line(net: str) -> str:
        pins = circuit.nets[net]
        if len(pins) <= _PINS_OF_A_NET:
            return f"- **{net}**: {', '.join(sorted(f'{pin.part}:{pin.number}' for pin in pins))}"
        if is_reference(circuit, net):
            return f"- **{net}**: {len(pins)} pins"
        some = sorted(pins, key=lambda pin: (pin.part not in large, reference_key(pin.part)))[:_PINS_OF_A_NET]
        return f"- **{net}**: {len(pins)} pins, among them {', '.join(f'{pin.part}:{pin.number}' for pin in some)}"

    lines = {net: line(net) for net in sorted(circuit.nets)}
    if _length(lines.values()) <= room:
        return list(lines.values())

    def weight(net: str) -> Tuple[bool, int]:
        pins: List[Pin] = circuit.nets[net]
        return not (is_rail(circuit, net) or is_reference(circuit, net)), -len({pin.part for pin in pins} & large)

    chosen = _cut([lines[net] for net in sorted(lines, key=weight)], room)
    return [*sorted(chosen), f"\n*{len(lines) - len(chosen)} more nets are not listed. schematic_get_nets finds them by name.*"]


def board_parts(board: PCBBoard, circuit: Circuit, room: int) -> Tuple[List[str], str]:
    """Return where the parts of *board* are in about *room* characters, ICs and connectors first, and what is missing."""
    def place(footprint: PCBFootprint) -> str:
        at, name = footprint.position, f"{footprint.reference} {footprint.value}".strip()
        turned = f", turned {at.angle:g}" if at.angle else ""
        return f"{name}, {footprint.name.rpartition(':')[2]} at {at.x:g}, {at.y:g}{turned}{', back' if footprint.side == 'B' else ''}"

    small = {part.reference: kind for part in circuit.parts.values() if (kind := kind_of(part)) in _SMALL}
    footprints = sorted(board.footprints, key=lambda one: (one.reference in small, reference_key(one.reference)))
    lines = [place(footprint) for footprint in footprints]
    if _length(lines) <= room:
        return lines, ""
    large = [line for line, footprint in zip(lines, footprints) if footprint.reference not in small]
    chosen = _cut(large, room)
    left = [f"{len(large) - len(chosen)} more parts such as ICs and connectors"] if len(chosen) < len(large) else []
    left += [f"{number} {kind}" for kind, number in Counter(_SMALL[kind] for kind in small.values()).most_common()]
    return chosen, f"{', '.join(left)}. pcb_get_footprint has one of them, pcb_nearby those around a place."


def board_nets(board: PCBBoard, circuit: Circuit, room: int) -> Tuple[List[str], str]:
    """Return the names of the nets of *board* in about *room* characters, supplies first, and what is missing."""
    names = [net for net in board.nets if net and not net.startswith("unconnected-(")]
    if _length(names) <= room:
        return names, ""

    def weight(net: str) -> int:
        return 0 if is_rail(circuit, net) or is_reference(circuit, net) else 2 if net.startswith("Net-(") else 1

    chosen = _cut(sorted(names, key=weight), room)
    return chosen, f"{len(names) - len(chosen)} more nets. schematic_get_nets finds them by name."


def _length(lines: Iterable[str]) -> int:
    return sum(len(line) + 1 for line in lines)


def _cut(lines: List[str], room: int) -> List[str]:
    chosen = []
    for line in lines:
        room -= len(line) + 1
        if room < 0:
            break
        chosen.append(line)
    return chosen
