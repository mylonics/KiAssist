"""Where a board can be measured, and in which order to do that when the first ones arrive.

A new board is powered from a supply with a current limit and followed from
its input to its last supply, because a wrong voltage early on destroys what
comes behind it.  The plan says at which part to hold the probe and what
should be there, as far as the schematic tells it.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from ..kicad_parser.pcb import PCBBoard
from .circuit import Circuit, Part, Pin, read_circuit
from .design import find_design
from .findings import Finding, Report
from .kinds import (
    capacitors_on, described, is_rail, is_reference, joined, kind_of, leaves_board, listed, pin_name, pin_names, poles,
    rail_behind, resistors_on, shown, value_of,
)
from .power_tree import PowerTree, Rail, power_tree
from .values import format_value

__all__ = ["BenchPlan", "bench_plan", "measuring_points", "plan_of", "programming_access", "sides_of"]

#: Parts a probe or a clip holds on to, the best first.
_ACCESS = ("testpoint", "connector", "jumper", "battery", "switch")
#: Parts with a pad one can still touch with a tip.
_TOUCH = ("capacitor", "resistor", "inductor", "ferrite", "fuse", "diode", "led")
_MADE = ("regulator", "switch", "amplifier")

# ------------------------------------------------------- where to measure


@dataclass(frozen=True)
class Probe:
    """A place to hold the tip of a probe."""

    part: Part
    pin: Pin
    kind: str
    side: str = ""  #: of the board, when there is one

    @property
    def is_made_for_it(self) -> bool:
        return self.kind in _ACCESS

    def __str__(self) -> str:
        name = self.part.reference if self.kind == "testpoint" else f"{self.part.reference} pin {self.pin.number}"
        return f"{name} ({self.side})" if self.side else name


def probe_for(circuit: Circuit, net: str, sides: Mapping[str, str] = {}) -> Optional[Probe]:
    """Return the best place on *net* to measure at, or ``None`` when only pins of chips are on it."""
    found = []
    for pin in circuit.nets.get(net, ()):
        part = circuit.part_of(pin)
        kind = kind_of(part)
        if kind in _ACCESS:
            rank = _ACCESS.index(kind)
        elif kind in _TOUCH and not part.dnp:
            # The largest capacitor is the easiest to reach.
            rank = 10.0 + _TOUCH.index(kind) - (min(value_of(part) or 0, 0.9) if kind == "capacitor" else 0)
        else:
            continue
        if not part.dnp:
            found.append((rank, len(found), Probe(part, pin, kind, sides.get(part.reference, ""))))
    return min(found)[2] if found else None


def _ground_of(circuit: Circuit, net: str) -> str:
    """Return the ground that belongs to a supply: that of its capacitors, or the largest."""
    beside = Counter(part.other_net(net) for part in capacitors_on(circuit, net))
    grounds = Counter({ground: number for ground, number in beside.items() if is_reference(circuit, ground)})
    if not grounds:
        grounds = Counter({one: len(pins) for one, pins in circuit.nets.items() if is_reference(circuit, one)})
    return grounds.most_common(1)[0][0] if grounds else ""


def _return_for(circuit: Circuit, net: str, probe: Optional[Probe], sides: Mapping[str, str]) -> str:
    """Return where the ground of the probe goes: the other side of the same capacitor, or the best place."""
    ground = _ground_of(circuit, net)
    if probe and probe.kind == "capacitor":
        if other := next((pin for pin in probe.part.pins if pin.net == ground), None):
            return str(Probe(probe.part, other, probe.kind, probe.side))
    place = probe_for(circuit, ground, sides) if ground else None
    return str(place) if place else ground


# ----------------------------------------------------------------- rules


def measuring_points(circuit: Circuit) -> Report:
    """Find supplies made on the board that nothing on it was put there to measure."""
    report, bare, evidence, fine = Report(), [], [], 0
    for net, rail in power_tree(circuit).rails.items():
        makers = [feed.part for feed in rail.feeds if feed.kind in _MADE]
        if not makers or not (rail.loads or rail.connectors):
            continue
        probe = probe_for(circuit, net)
        if probe and probe.is_made_for_it:
            fine += 1
            continue
        bare.append(net)
        evidence.append(f"{net}, made by {listed(makers)}: " + (f"only {probe}" if probe else "only pins of chips"))
    grounds = [net for net in circuit.nets if is_reference(circuit, net)]
    if bare:
        no_ground = not any((probe := probe_for(circuit, net)) and probe.is_made_for_it for net in grounds)
        report.findings.append(Finding(
            "test-points", "note",
            f"There is no test point or connector on {listed(bare, 8)}, so {'they are' if len(bare) > 1 else 'it is'} hard "
            "to measure when the first boards arrive.",
            tuple(evidence), (), tuple(bare),
            f"Add a test point to {'each of ' if len(bare) > 1 else ''}{listed(bare, 8)}"
            + (", and one to the ground near them." if no_ground else "."),
        ))
    if fine:
        report.checked.append(f"Places to measure: {fine} suppl{'y has' if fine == 1 else 'ies have'} a test point or connector")
    return report


@dataclass(frozen=True)
class _Port:
    """One way to get a program into a chip."""

    name: str
    pins: Tuple[Tuple[str, str], ...]  #: what the line is called, and the names of its pin
    chips: str = ""  #: only for these


def _isp(mosi: str, miso: str, sck: str, reset: str, chips: str) -> _Port:
    return _Port("ISP", (
        ("MOSI", f"MOSI|{mosi}"), ("MISO", f"MISO|{miso}"), ("SCK", f"SCK|{sck}"), ("RESET", f"N?RESET|{reset}"),
    ), chips)


_PORTS = (
    _Port("SWD", (("SWDIO", r"PA13|SWDIO"), ("SWCLK", r"PA14|SWCLK|SWDCLK")), r"STM32|GD32[FE]|AT32F|CH32F|PY32"),
    _Port("SWD", (("SWDIO", r"SWDIO(_TMS)?|SWD"), ("SWCLK", r"SWD?CLK(_TCK)?"))),
    _Port("SWIO", (("SWIO", r"SWIO|PD1|PA13"),), r"CH32[VLX]"),
    _Port("UPDI", (("UPDI", r"UPDI"),)),
    _isp("PB3", "PB4", "PB5", "PC6", r"ATmega(48|88|168|328)"),
    _isp("PB0", "PB1", "PB2", "PB5", r"ATtiny(13|25|45|85)"),
    _isp("PB2", "PB3", "PB1", "RST", r"ATmega(16U4|32U4|640|1280|2560|1281|2561)"),
    _isp("MOSI", "MISO", "SCK", "RST", r"ATmega|ATtiny"),
    _Port("UART", (("TX", r"U0TXD|TXD0|TXD|TX0?|GPIO1|IO1"), ("RX", r"U0RXD|RXD0|RXD|RX0?|GPIO3|IO3")), r"ESP32(?!-?[SCHP]\d)|ESP8266|ESP-?(12|WROOM|WROVER)"),
    _Port("UART", (("TX", r"U0TXD|TXD0|TXD|TX0?"), ("RX", r"U0RXD|RXD0|RXD|RX0?")), r"ESP32-?[SCHP]\d"),
    _Port("JTAG", (("TMS", r"TMS"), ("TCK", r"TCK"), ("TDI", r"TDI"), ("TDO", r"TDO"))),
    _Port("USB", (("D-", r"(USB_?)?(D-|DM|DN)|USBDM|USB_DM|PA11|GPIO19|IO19"), ("D+", r"(USB_?)?(D\+|DP)|USBDP|USB_DP|PA12|GPIO20|IO20")),
          # Only chips that come with a loader for it.
          r"RP2040|RP235\d|ESP32-?(S[23]|C[36]|H2)|STM32(F0[47]2|F4|F7|H7|L4|G4|U5)|ATmega\d+U"),
)
_CONTROLLERS = re.compile(
    r"STM32|GD32|AT32F|CH32|PY32|RP2040|RP235\d|nRF5\d|SAM[DELCSRGV]\d\d|ATmega|ATtiny|ESP32|ESP8266|ESP-?(12|WROOM|WROVER)|"
    r"MSP43\d|PIC(12|16|18|24|32)|LPC\d|MK\d\d|MKL|EFM32|EFR32|CC(13|25|26)\d\d", re.IGNORECASE)


@dataclass(frozen=True)
class Access:
    """A way into a chip, and where its lines can be reached."""

    chip: Part
    port: str
    #: The line, its pin, and the parts it goes to; none when it leads nowhere.
    lines: Tuple[Tuple[str, Pin, Tuple[str, ...]], ...]

    @property
    def is_open(self) -> bool:
        return all(places for _, _, places in self.lines)

    def __str__(self) -> str:
        return f"{self.port}: " + ", ".join(
            f"{line} {shown(pin)} {'at ' + listed(places, 3) if places else 'leads nowhere'}" for line, pin, places in self.lines
        )


def _places(circuit: Circuit, chip: Part, pin: Pin) -> Tuple[str, ...]:
    if not pin.net:
        return ()
    found: Dict[str, None] = {}
    for net in joined(circuit, pin.net, 1000):
        if is_rail(circuit, net) or is_reference(circuit, net):
            continue
        for there in circuit.nets.get(net, ()):
            part = circuit.part_of(there)
            if part is chip or part.dnp:
                continue
            # Another chip may be the programmer or a USB converter.
            if kind_of(part) in ("testpoint", "connector", "jumper", "ic", "other"):
                found[str(Probe(part, there, kind_of(part)))] = None
    return tuple(found)


def controllers(circuit: Circuit) -> List[Part]:
    """Return the chips that need a program."""
    return [part for part in circuit.parts.values()
            if not part.dnp and len(part.pins) >= 6 and kind_of(part) in ("ic", "other") and _CONTROLLERS.search(described(part))]


def programming_ports(circuit: Circuit, chip: Part) -> List[Access]:
    """Return the ways to program *chip* whose pins the schematic names."""
    found: Dict[str, Access] = {}
    for port in _PORTS:
        if port.name in found or port.chips and not re.search(port.chips, described(chip), re.IGNORECASE):
            continue
        lines = []
        for line, names in port.pins:
            pin = next((pin for pin in chip.pins if any(re.fullmatch(names, name) for name in pin_names(pin))), None)
            if pin is None:
                break
            lines.append((line, pin, _places(circuit, chip, pin)))
        else:
            found[port.name] = Access(chip, port.name, tuple(lines))
    return list(found.values())


def programming_access(circuit: Circuit) -> Report:
    """Find chips that no program can get into once they are soldered."""
    report = Report()
    for chip in controllers(circuit):
        name = f"{chip.reference} ({chip.value})"
        ports = programming_ports(circuit, chip)
        if not ports:
            report.not_checked.append(f"How {name} is programmed: its pins have no names KiAssist knows")
        elif ways := [access for access in ports if access.is_open]:
            report.checked.append(f"Programming of {name}: {'; '.join(map(str, ways))}")
        else:
            nets = [pin.net for access in ports for _, pin, places in access.lines if pin.net and not places]
            report.findings.append(Finding(
                "programming-access", "warning", f"No program can get into {name} once it is on the board.",
                (*map(str, ports), "right only if the chip is programmed before it is soldered, or in a way not listed here"),
                (chip.reference,), tuple(dict.fromkeys(nets)),
                f"Bring the {ports[0].port} pins {listed(shown(pin) for _, pin, _ in ports[0].lines)}, reset, supply and ground "
                "to a connector or test points.", chip.sheet,
            ))
    return report


# ------------------------------------------------------------------ plan


@dataclass
class Step:
    title: str
    do: str
    #: What to measure: where, and what should be there.
    rows: List[Dict[str, str]] = field(default_factory=list)
    if_not: str = ""


@dataclass
class BenchPlan:
    """What to do with the first boards, in this order."""

    steps: List[Step] = field(default_factory=list)
    #: What the schematic does not tell, to be looked up before.
    open_questions: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "steps": [{key: value for key, value in vars(step).items() if value} for step in self.steps],
            "open_questions": self.open_questions,
        }

    def markdown(self, name: str) -> str:
        """Return the plan as a list to print and fill in."""
        said = [f"# First tests of {name}", "", "Go on to the next step only when the one before is right."]
        for number, step in enumerate(self.steps, 1):
            said += ["", f"## {number}. {step.title}", "", step.do]
            if step.rows:
                columns = list(dict.fromkeys(key for row in step.rows for key in row))
                said += ["", f"| {' | '.join(columns)} | measured |", "|" + " --- |" * (len(columns) + 1)]
                said += [f"| {' | '.join(row.get(key, '').replace('|', '/') for key in columns)} | |" for row in step.rows]
            if step.if_not:
                said += ["", f"If not: {step.if_not}"]
        if self.open_questions:
            said += ["", "## To look up before", "", *(f"- {line}" for line in self.open_questions)]
        return "\n".join(said) + "\n"


def _in_order(tree: PowerTree) -> List[Rail]:
    """Return the supplies from the input to the last one."""
    depth: Dict[str, int] = {}

    def of(net: str, above: Tuple[str, ...] = ()) -> int:
        if net not in depth:
            rail = tree.rails.get(net)
            sources = {source for feed in rail.feeds for source in feed.sources} if rail else set()
            depth[net] = 1 + max((of(source, (*above, net)) for source in sources - {*above, net}), default=-1)
        return depth[net]

    # One without a source comes last: nothing on the board says when it is there.
    return sorted(tree.rails.values(), key=lambda rail: (not rail.feeds, of(rail.net), rail.net))


def _expected(rail: Rail) -> str:
    if rail.voltage is None:
        return "not known"
    volts = rail.voltage.volts
    span = " to ".join(format_value(volts * part, "V") for part in (0.95, 1.05))
    return f"{format_value(volts, 'V')} ({span})" + ("" if rail.voltage.certain else ", assumed")


_ENABLE = re.compile(r"N?(EN(ABLE)?\d?|SHDN|SHUTDOWN|ON|CE|RUN|UVLO)N?\d?")
_LEVEL = re.compile(r"N?(EN(ABLE)?|SHDN|SHUTDOWN|RST|RESET|MR|MCLR|BOOT\d?|CHIP_PU|CHIP_EN|CH_PD|STBY|SLEEP|XRES|RUN|PG|PGOOD)N?#?\d?")


def _level_of(circuit: Circuit, net: str) -> str:
    """Say what the resistors on a control line make of it."""
    if rail := rail_behind(circuit, net):
        return f"high, tied to {rail}"
    if is_reference(circuit, net):
        return "low, tied to ground"
    up, down = [], []
    for link in resistors_on(circuit, net):
        if rail := rail_behind(circuit, link.net):
            up.append((link, rail))
        elif is_reference(circuit, link.net):
            down.append(link)
    if up and down:
        return f"between {up[0][0].part.reference} and {down[0].part.reference}, work it out"
    if up:
        return f"high, {up[0][0].part.reference} pulls it to {up[0][1]}"
    return f"low, {down[0].part.reference} pulls it down" if down else ""


def _look(circuit: Circuit) -> Step:
    placed = [part for part in circuit.parts.values() if not part.dnp and part.on_board]
    turned = [part.reference for part in placed if poles(part) or kind_of(part) in ("diode", "led", "ic", "transistor")]
    empty = [part.reference for part in circuit.parts.values() if part.dnp and part.on_board]
    said = ("Without power, compare the board with the drawing under a magnifier: every part there, no solder between pins, and "
            f"the right way round: {listed(turned, 30)}." if turned else "Without power, look for missing parts and solder between pins.")
    return Step("Look at the board", said + (f" These stay empty: {listed(empty, 20)}." if empty else ""))


def _supplies(circuit: Circuit, rails: List[Rail], sides: Mapping[str, str]) -> Tuple[List[Step], List[str]]:
    resistance, volts, inputs, unknown = [], [], [], []
    for rail in rails:
        if rail.voltage and not rail.voltage.volts:
            continue
        probe = probe_for(circuit, rail.net, sides)
        chips = [shown(pin) for pin in circuit.nets[rail.net] if kind_of(circuit.part_of(pin)) == "ic"]
        place = str(probe) if probe else f"pin of a chip, {chips[0]}" if chips else ""
        if not place:
            continue
        ground = _return_for(circuit, rail.net, probe, sides)
        resistance.append({"supply": rail.net, "from": place, "to": ground, "expected": "clearly above 0 Ω"})
        if rail.voltage is None:
            unknown.append(f"The voltage of {rail.net}: the schematic does not tell it.")
        if not rail.feeds:
            unknown.append(f"Where {rail.net} comes from: no part on the board makes it.")
        makers = [feed for feed in rail.feeds if feed.sources]
        if rail.feeds and not makers:
            inputs.append({
                "supply": rail.net, "connect at": listed((feed.part for feed in rail.feeds), 3),
                "voltage": format_value(rail.voltage.volts, "V") if rail.voltage else "not known",
            })
        hints = [f"input {listed(feed.sources, 3)}" for feed in makers[:1]]
        for feed in makers[:1]:
            part = circuit.parts.get(feed.part)
            for pin in part.pins if part else ():
                if any(_ENABLE.fullmatch(name) for name in pin_names(pin)) and pin.net:
                    level = _level_of(circuit, pin.net)
                    hints.append(f"{shown(pin)}" + (f" ({level})" if level else f" on {pin.net}"))
        volts.append({
            "supply": rail.net, "made by": listed((feed.part for feed in rail.feeds), 3) or "not known", "at": place,
            "ground": ground, "expected": _expected(rail), "if missing, check": ", ".join(hints),
        })
    steps = [Step(
        "Resistance of the supplies", "Without power, measure from each supply to ground. A capacitor charges, so wait until the "
        "number stands still, and try the other polarity when it is low.", resistance,
        "a value near 0 Ω is a short. Do not switch on. Look for solder at the parts of that supply first.",
    )] if resistance else []
    if inputs:
        steps.append(Step(
            "First power", "Use a laboratory supply: set the voltage before you connect it, and a current limit of 50 mA. Raise the "
            "limit only while the voltage of the input is too low and nothing gets warm."
            + (" Begin with one of these inputs and leave the others open." if len(inputs) > 1 else ""), inputs,
            "when the supply stays in its limit, switch off and find the part that gets warm.",
        ))
    if volts:
        steps.append(Step(
            "Supplies, from the input on", "Measure each one before the next. Leave displays, motors, radios and other boards "
            "unplugged.", volts, "do not go on with a voltage that is too high. It destroys what is behind it.",
        ))
    return steps, unknown


def _controls(circuit: Circuit, sides: Mapping[str, str]) -> Optional[Step]:
    rows, seen = [], set()
    for part in circuit.parts.values():
        if part.dnp or kind_of(part) != "ic":
            continue
        for pin in part.pins:
            if not pin.net or pin.net in seen or is_rail(circuit, pin.net) or is_reference(circuit, pin.net):
                continue
            if not any(_LEVEL.fullmatch(name) for name in pin_names(pin)):
                continue
            if level := _level_of(circuit, pin.net):
                seen.add(pin.net)
                probe = probe_for(circuit, pin.net, sides)
                rows.append({"line": shown(pin), "at": str(probe) if probe else "the pin itself", "expected": level})
    return Step("Reset, enable and boot lines", "With power, each line must be at the level its resistor gives it.", rows[:40],
                "a chip that pulls the line, a button that is closed, or a part that is missing.") if rows else None


def _programming(circuit: Circuit) -> Optional[Step]:
    rows = []
    for chip in controllers(circuit):
        for access in programming_ports(circuit, chip):
            if access.is_open:
                rows.append({
                    "chip": f"{chip.reference} ({chip.value})", "through": access.port,
                    "at": ", ".join(f"{line} {listed(places, 2)}" for line, _, places in access.lines),
                    "expected": "the programmer reads the name of the chip",
                })
    return Step(
        "Programmer", "Connect ground first. Read the name of the chip before you write anything, then load a program that only "
        "blinks an LED or prints a line.", rows, "check the supply at the pins of the chip, reset, and the boot lines of the step before.",
    ) if rows else None


def _signals(circuit: Circuit, sides: Mapping[str, str]) -> List[Step]:
    from .rules import _i2c_line

    steps, clocks, buses, seen = [], [], [], set()
    for part in circuit.parts.values():
        if not part.dnp and kind_of(part) in ("crystal", "resonator", "oscillator"):
            clocks.append({"clock": f"{part.reference} ({part.value})", "expected": "the frequency on it, at a clock output of the chip"})
    for net in circuit.nets:
        if net in seen or not _i2c_line(circuit, net):
            continue
        line = [one for one in joined(circuit, net, 1000) if not (is_rail(circuit, one) or is_reference(circuit, one))]
        seen.update(line)
        pulls = [rail for one in line for link in resistors_on(circuit, one) if (rail := rail_behind(circuit, link.net))]
        if pulls and (probe := probe_for(circuit, net, sides)):
            buses.append({"line": net, "at": str(probe), "expected": f"high, {pulls[0]}, while nothing is sent"})
    if clocks:
        steps.append(Step(
            "Clocks", "A probe at a crystal stops it or changes its frequency. Let the program put the clock on a pin and measure there.",
            clocks, "load capacitors of the wrong value, or a crystal that is turned.",
        ))
    if buses:
        steps.append(Step(
            "I²C", "Measure while nothing is sent, then let the program ask every address and compare the answers with the datasheets.",
            buses, "a line that stays low is held by a chip without supply, or shorted.",
        ))
    return steps


def bench_plan(circuit: Circuit, sides: Mapping[str, str] = {}) -> BenchPlan:
    """Work out in which order to test a new board.

    Args:
        sides: The side of the board each part is on, by reference, when there is a board.
    """
    rails = _in_order(power_tree(circuit))
    supplies, unknown = _supplies(circuit, rails, sides)
    out = {part.reference for rail in rails for part in leaves_board(circuit, [rail.net]) if kind_of(part) == "connector"}
    entries = {feed.part for rail in rails for feed in rail.feeds if not feed.sources}
    rest = sorted(out - entries)
    steps = [_look(circuit), *supplies, _controls(circuit, sides), _programming(circuit), *_signals(circuit, sides)]
    if rest:
        steps.append(Step(
            "One thing after another", f"Plug in what belongs to {listed(rest, 15)} one at a time, and look at the current of the "
            "laboratory supply each time.",
        ))
    return BenchPlan([step for step in steps if step], unknown)


def sides_of(path: Path) -> Dict[str, str]:
    """Return the side of each part of the board at *path*, or nothing when there is no such board."""
    try:
        board = PCBBoard.load(path)
    except (OSError, ValueError):
        return {}
    return {footprint.reference: "back" if footprint.layer == "B.Cu" else "front" for footprint in board.footprints}


def plan_of(path: str) -> Dict[str, Any]:
    """Return the plan for the design at *path*, with what is missing to follow it."""
    design, circuit = find_design(path), read_circuit(path)
    report = measuring_points(circuit)
    report.add(programming_access(circuit))
    board = design.root if design.is_board else design.root.with_suffix(".kicad_pcb")
    plan = bench_plan(circuit, sides_of(board))
    return {**plan.to_dict(), "missing": [finding.to_dict() for finding in report.sorted_findings()],
            "not_checked": report.not_checked}
