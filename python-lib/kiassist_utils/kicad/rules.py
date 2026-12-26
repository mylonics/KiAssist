"""Electrical rules that a program can check on a schematic.

KiCad's ERC knows the kinds of pins; these rules know what a pull-up, a divider
or a crystal is for.  A check that cries wolf gets switched off, so a rule only
reports what the schematic shows.  Whatever depends on a datasheet or on
another board ends up in ``not_checked``, with the reason.
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from types import MappingProxyType
from typing import Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from .bench import measuring_points, programming_access
from .circuit import Circuit, Part, Pin, reference_of
from .findings import Finding, Report
from .kinds import (
    Amplifier, Fet, Link, amplifiers, capacitors_on, chip_size, described, devices, fets, is_rail, is_reference, joined, kind_of,
    leaves_board, led_poles, library_name, listed, named_voltage, part_number, pin_name, pin_names, pins_of,
    polarity, poles, protects, rail_behind, rating_of, resistors_on, shown, supply_pins, value_of,
)
from .power_tree import Voltage, feedbacks, power_tree, voltages
from .values import format_value, parse_value

logger = logging.getLogger(__name__)


def _finding(rule: str, severity: str, message: str, evidence: Iterable[str], parts: Iterable[Part],
             nets: Iterable[str], fix: str) -> Finding:
    parts = list(parts)
    references = tuple(dict.fromkeys(part.reference for part in parts))
    return Finding(rule, severity, message, tuple(evidence), references, tuple(dict.fromkeys(nets)), fix,
                   parts[0].sheet if parts else "")


def _count(number: int, word: str, plural: str = "") -> str:
    return f"{number} {word if number == 1 else plural or word + 's'}"


def _volts(value: float) -> str:
    return format_value(value, "V")


def _ohms(value: float) -> str:
    return format_value(value, "Ω")


# ------------------------------------------------------------------ I²C

#: Translators with pull-ups inside.
_OWN_PULL_UPS = re.compile(r"(TXS|NTS)01\d\d|PCA9617|LTC4311", re.IGNORECASE)
_I2C_NAME = re.compile(r"(?:^|[^A-Z]|I2C)(SDA|SCL)\d*(?:$|[^A-Z])")


def _i2c_line(circuit: Circuit, net: str) -> bool:
    if is_rail(circuit, net) or is_reference(circuit, net):
        return False
    if not net.startswith("Net-(") and _I2C_NAME.search(net.rsplit("/", 1)[-1].upper()):
        return True
    return any(_i2c_pin(circuit, pin) for pin in circuit.nets[net])


def _i2c_pin(circuit: Circuit, pin: Pin) -> bool:
    """Say if a pin is for I²C only.  Displays call the lines of an SPI bus SDA and SCL as well."""
    part = circuit.part_of(pin)
    if kind_of(part) != "ic" or not re.fullmatch(r"(I2C\d?_?)?(SDA|SCL)\d?", pin_name(pin)):
        return False
    selects = [p for p in part.pins if re.fullmatch(r"N?(CS|SS|CE|CSB|CSN)N?", pin_name(p))]
    return not any(p.net and not rail_behind(circuit, p.net) and not is_reference(circuit, p.net) for p in selects)


def i2c_pull_ups(circuit: Circuit) -> Report:
    report, seen = Report(), set()
    known = voltages(circuit)
    buses: Dict[Tuple[str, ...], List[Tuple[str, List[Tuple[Link, str]]]]] = {}
    missing: Dict[Tuple[str, ...], List[str]] = {}
    outside: List[str] = []
    fine: Dict[str, List[str]] = {}
    for net in circuit.nets:
        if net in seen or not _i2c_line(circuit, net):
            continue
        # A small resistor in series does not split the bus.
        line = joined(circuit, net, 1000)
        line = [part for part in line if part == net or not (is_rail(circuit, part) or is_reference(circuit, part))]
        seen.update(line)
        chips = devices(circuit, line)
        away = leaves_board(circuit, line)
        # One chip alone uses its two pins for something else.
        if len(chips) + len(away) < 2 or not chips:
            continue
        key = tuple(chip.reference for chip in chips)
        links = [link for here in line for link in resistors_on(circuit, here) if link.net not in line]
        pulls = [(link, rail) for link in links if (rail := rail_behind(circuit, link.net))]
        if pulls:
            buses.setdefault(key, []).append((net, pulls))
        elif any(_OWN_PULL_UPS.search(described(chip)) for chip in chips):
            fine.setdefault("inside a level shifter", []).append(net)
        elif unclear := [link for link in links if not is_reference(circuit, link.net)]:
            report.not_checked.append(
                f"I²C pull-ups of {net}: {unclear[0]} may be one, but that net is not a known supply")
        elif away:
            outside.append(f"{net} (goes to {listed((part.reference for part in away), 3)})")
        else:
            missing.setdefault(key, []).append(net)
    for key, nets in missing.items():
        chips = [circuit.parts[reference] for reference in key]
        report.findings.append(_finding(
            "i2c-pull-ups", "warning",
            f"The I²C {'lines' if len(nets) > 1 else 'line'} {listed(nets)} between {listed(key)} "
            f"{'have' if len(nets) > 1 else 'has'} no pull-up resistors.",
            [f"{net}: {listed(shown(pin) for pin in circuit.nets[net])}, no resistor to a supply" for net in nets],
            chips, nets, f"Add a 4.7k pull-up resistor from each of {listed(nets)} to the supply of the I²C chips.",
        ))
    if outside:
        report.not_checked.append(f"I²C pull-ups of {listed(outside, 6)}: "
                                  "none on this board, they may be on the other side")
    for lines in buses.values():
        _pull_up_rails(lines, known, report)
        for net, pulls in lines:
            if good := _pull_up_value(net, pulls, known, report):
                fine.setdefault(good, []).append(net)
    report.checked += [f"I²C pull-ups: {what} for {listed(nets)}" for what, nets in fine.items()]
    return report


def _pull_up_rails(lines: List[Tuple[str, List[Tuple[Link, str]]]], known: Dict[str, Voltage],
                   report: Report) -> None:
    """Compare the supplies of all pull-ups of one bus."""
    pulls = [(net, link, rail, known[rail].volts) for net, links in lines for link, rail in links if rail in known]
    volts = sorted({round(level, 2) for *_, level in pulls})
    # 3.3 V and 3.0 V get along.
    if len(volts) < 2 or volts[-1] - volts[0] < 0.4:
        return
    one_line = any(len({round(level, 2) for net, _, _, level in pulls if net == line}) > 1 for line, _ in lines)
    nets = [net for net, _ in lines]
    report.findings.append(_finding(
        "i2c-pull-up-supplies", "error" if one_line else "warning",
        f"The pull-ups of the I²C lines {listed(nets)} go to supplies of {listed(map(_volts, volts))}.",
        [f"{link.part.reference} ({link.part.value}) pulls {net} to {rail}, {_volts(level)}"
         for net, link, rail, level in pulls],
        [link.part for _, link, _, _ in pulls], nets,
        f"Connect all pull-ups of {listed(nets)} to the same supply, the one of the I²C chip with the lowest voltage.",
    ))


def _pull_up_value(net: str, pulls: List[Tuple[Link, str]], known: Dict[str, Voltage], report: Report) -> str:
    """Report pull-ups that are too strong or too weak, and return what the good ones are."""
    unread = [link.part.reference for link, _ in pulls if not link.ohms]
    if unread:
        report.not_checked.append(f"I²C pull-up value on {net}: the value of {listed(unread)} could not be read")
        return ""
    total = 1 / sum(1 / link.ohms for link, _ in pulls if link.ohms)
    volts = max((known[rail].volts for _, rail in pulls if rail in known), default=3.3)
    # A chip only has to pull 3 mA down to 0.4 V; above 25k even 50 pF of wiring is too slow for 100 kHz.
    lowest = (volts - 0.4) / 0.003
    texts = [f"{link.part.reference} ({link.part.value}) to {rail}" for link, rail in pulls]
    small = total < lowest / 2
    if small or total > 25_000:
        report.findings.append(_finding(
            "i2c-pull-up-value", "warning", f"The pull-ups on {net} are {_ohms(total)} together, "
            + (f"so the chips have to sink {format_value(volts / total, 'A')}."
               if small else "too weak for an I²C bus."),
            [*texts, f"usual are 2.2k to 10k; at {_volts(volts)} I²C asks for at least {_ohms(round(lowest, -1))}"
             if small else "usual are 2.2k to 10k"],
            [link.part for link, _ in pulls], [net],
            f"{'Remove some of the pull-ups on' if small and len(pulls) > 1 else 'Change the pull-up on'} {net} "
            "so that they are about 4.7k together.",
        ))
        return ""
    return f"{_ohms(total)} to {listed(rail for _, rail in pulls)}"


# --------------------------------------------------- outputs without a high

def open_drain_pull_ups(circuit: Circuit) -> Report:
    report, fine, unsure = Report(), 0, []
    for net, pins in circuit.nets.items():
        pins = [pin for pin in pins if not circuit.part_of(pin).dnp]
        drains = [pin for pin in pins if pin.kind == "open_collector" and kind_of(circuit.part_of(pin)) == "ic"]
        readers = [pin for pin in pins if pin.kind == "input" and kind_of(circuit.part_of(pin)) == "ic"]
        if not drains or not readers or _i2c_line(circuit, net) or is_rail(circuit, net) or is_reference(circuit, net):
            continue
        if any(pin.kind in ("output", "tri_state", "power_out", "open_emitter") for pin in pins):
            continue
        line = joined(circuit, net, 1000)
        if any(link.net not in line for here in line for link in resistors_on(circuit, here)):
            fine += 1
            continue
        if any(rail_behind(circuit, here) for here in line):
            continue
        if any(pin.kind != "open_collector"
               for pin in pins if pin not in readers and kind_of(circuit.part_of(pin)) != "capacitor"):
            unsure.append(f"{shown(drains[0])} on {net}")
            continue
        report.findings.append(_finding(
            "open-drain-pull-up", "warning",
            f"{listed(shown(pin) for pin in drains)} can only pull {net} low, and no resistor pulls it high.",
            [f"{listed(shown(pin) for pin in drains)}: open-drain output",
             f"read by {listed(shown(pin) for pin in readers)}",
             f"no resistor on {net}"],
            [circuit.part_of(pin) for pin in (*drains, *readers)], [net],
            f"Add a 10k pull-up resistor from {net} to the supply of {readers[0].part}.",
        ))
    if fine:
        report.checked.append(f"Pull-ups of open-drain outputs: {_count(fine, 'net')}")
    if unsure:
        report.not_checked.append(f"Pull-ups of {listed(unsure, 6)}: none on the board; "
                                  "right only if a chip on the net has one inside or it comes in through a connector")
    return report


#: Chips whose datasheet says that these pins must not be left open.
_NEEDS_LEVEL: Tuple[Tuple[str, str, str], ...] = (
    (r"(ESP32|ESP8266|ESP-(12|WROOM))(?!.*(Dev|Node|Feather|XIAO|Mini\b))", r"EN|CHIP_PU|CHIP_EN|CH_PD", "a pull-up"),
    (r"STM32(F[0-47]|H7|L[01])", r"BOOT0", "a pull-down"),
)
_CONTROL = re.compile(
    r"N?(EN(ABLE)?|SHDN|SHUTDOWN|RST|RESET|MR|MCLR|OE|CE|BOOT\d|CHIP_PU|CHIP_EN|CH_PD|INH|STBY|SLEEP|XRES)N?#?\d?")


def floating_control_pins(circuit: Circuit) -> Report:
    report, fine, unsure = Report(), 0, []
    for part in circuit.parts.values():
        if part.dnp or kind_of(part) != "ic":
            continue
        for pin in part.pins:
            # An unconnected pin is KiCad's to report.
            if not pin.net or pin.kind in ("output", "power_out"):
                continue
            if not any(_CONTROL.fullmatch(name) for name in pin_names(pin)):
                continue
            if not _only_passive(circuit, pin):
                fine += 1
                continue
            needs = next((needs for chip, name, needs in _NEEDS_LEVEL if re.search(chip, described(part), re.IGNORECASE)
                          and any(re.fullmatch(name, one) for one in pin_names(pin))), "")
            others = listed(p.part for p in circuit.nets[pin.net] if p.part != part.reference) or "nothing else"
            if not needs:
                unsure.append(shown(pin))
                continue
            report.findings.append(_finding(
                "floating-control-pin", "error",
                f"Nothing sets the level of {shown(pin)} of {part.value or part.reference}.",
                [f"on {pin.net} there is {others}, no resistor to a supply or ground and no output",
                 f"the chip has no pull resistor inside on this pin and needs {needs}"],
                [part], [pin.net], f"Add {needs} resistor of 10k to {shown(pin)}.",
            ))
    if fine:
        report.checked.append(f"Enable, reset and boot pins: {fine} have a defined level")
    if unsure:
        report.not_checked.append(f"Level of {listed(unsure)}: nothing on the board sets it; "
                                  "right only if the chip has a pull-up or pull-down inside")
    return report


def _only_passive(circuit: Circuit, pin: Pin) -> bool:
    """Say if nothing on the net of *pin* gives it a level: only capacitors, buttons, test points."""
    line = joined(circuit, pin.net, 1000)
    for net in line:
        if is_rail(circuit, net) or is_reference(circuit, net):
            return False
        for other in circuit.nets[net]:
            part = circuit.part_of(other)
            if part.dnp or part.reference == pin.part:
                continue
            if kind_of(part) in ("capacitor", "testpoint", "switch"):
                continue
            ends = [link.net for link in resistors_on(circuit, net) if link.part is part]
            if kind_of(part) == "resistor" and all(end in line for end in ends):
                continue
            return False
    return True


#: Pins that let a chip run at a high level, as the symbol names them, and those that stop it at a low one.
_RUNS_HIGH = re.compile(r"EN\d?|ENABLE\d?|CHIP_PU|CHIP_EN|CH_PD")
_STOPS_LOW = re.compile(r"SHDN|SHUTDOWN|SD|RST|RESET|MR|MCLR|XRES|STBY|SLEEP|PWRDN|PDN")


def switched_off(circuit: Circuit) -> Report:
    """Find the chips that can never run, because the pin that lets them is tied to the wrong level."""
    report, fine = Report(), 0
    for part in circuit.parts.values():
        if part.dnp or kind_of(part) != "ic":
            continue
        off, on = [], 0
        for pin in part.pins:
            # An active-low pin is ~{EN}, nEN, EN_N or EN# in a symbol.  Only the bar is certain.
            barred = "~{" in pin.name
            if any(_RUNS_HIGH.fullmatch(name) for name in pin_names(pin)):
                stops = 1 if barred else 0
            elif barred and any(_STOPS_LOW.fullmatch(name) for name in pin_names(pin)):
                stops = 0
            else:
                continue
            level = _tied_to(circuit, pin)
            if level is None:
                continue
            if level == stops:
                off.append((pin, stops))
            else:
                on += 1
        fine += on
        # Of a chip with several channels some may be switched off on purpose.
        if not off or on:
            continue
        pin, stops = off[0]
        report.findings.append(_finding(
            "switched-off", "error",
            f"{part.reference} ({part.value}) can never run: {shown(pin)} is always {'high' if stops else 'low'}.",
            [f"{shown(pin)} is on {pin.net}" + ("" if _supplied(circuit, pin.net) else ", with nothing but a resistor"),
             f"its symbol says that a {'high' if stops else 'low'} level stops the chip"],
            [part], [pin.net],
            f"Connect {shown(pin)} to {'ground' if stops else 'the supply of ' + part.reference}, or to what has to switch it.",
        ))
    if fine:
        report.checked.append(f"Enable and reset pins with a fixed level: {fine} let their chip run")
    return report


def _tied_to(circuit: Circuit, pin: Pin) -> Optional[int]:
    """Return 0 or 1 when *pin* is on a ground or a supply for good, also through a resistor, else ``None``."""
    if not pin.net or _supplied(circuit, pin.net):
        return polarity(circuit, pin.net) if pin.net else None
    links = resistors_on(circuit, pin.net)
    pulls = {link.part.reference for link in links}
    others = [other for other in circuit.nets[pin.net] if other != pin and not circuit.part_of(other).dnp]
    if not links or any(other.part not in pulls and kind_of(circuit.part_of(other)) != "capacitor" for other in others):
        return None
    levels = {polarity(circuit, link.net) for link in links}
    return levels.pop() if len(levels) == 1 else None


# ----------------------------------------------------------- amplifiers

def amplifier_feedback(circuit: Circuit) -> Report:
    """Find amplifiers with their inputs swapped: what comes back from the output only reaches the + input."""
    report, fine = Report(), 0
    every = [amplifier for part in circuit.parts.values() if not part.dnp for amplifier in amplifiers(part)]
    inputs = {pin.id: amplifier for amplifier in every for pin in (amplifier.plus, amplifier.minus)}
    for amplifier in every:
        part, output, plus, minus = amplifier.part, amplifier.output, amplifier.plus, amplifier.minus
        if not (output.net and plus.net and minus.net) or _supplied(circuit, output.net):
            continue
        reached = _reached(circuit, output.net)
        if minus.net in reached:
            fine += 1
            continue
        if plus.net not in reached or _goes_on(circuit, amplifier, reached, inputs):
            continue
        way = [reference for reference in reached[plus.net] if reference]
        report.findings.append(_finding(
            "positive-feedback", "warning",
            f"The output of {part.reference} ({part.value}) goes back to its + input only, so it switches between its "
            "limits and does not amplify.",
            [f"{shown(output)} on {output.net} reaches {shown(plus)} on {plus.net}{f' through {listed(way)}' if way else ''}",
             f"nothing leads from the output to {shown(minus)}, which is on {minus.net}",
             "right only if it is meant as a comparator with hysteresis"],
            [part, *(circuit.parts[reference] for reference in way)], [output.net, plus.net, minus.net],
            f"To amplify, swap the inputs: {plus.net} to {shown(minus)}, and {minus.net} to {shown(plus)}.",
        ))
    if fine:
        report.checked.append(f"Feedback of {_count(fine, 'amplifier')} goes to the - input")
    return report


_PASSIVE = ("resistor", "capacitor", "inductor", "ferrite", "diode", "led", "thermistor", "potentiometer", "fuse", "jumper")


def _reached(circuit: Circuit, start: str) -> Dict[str, Tuple[str, ...]]:
    """Return the signals that passive parts join to *start*, each with the parts on the way."""
    found: Dict[str, Tuple[str, ...]] = {start: ()}
    waiting = [start]
    while waiting:
        net = waiting.pop(0)
        for part in circuit.parts_on(net):
            if kind_of(part) not in _PASSIVE or len(part.pins) > 4:
                continue
            for other in part.nets():
                if other not in found and not _supplied(circuit, other):
                    found[other] = (*found[net], part.reference)
                    waiting.append(other)
    return found


def _goes_on(circuit: Circuit, amplifier: Amplifier, nets: Iterable[str], inputs: Dict[str, Amplifier]) -> bool:
    """Say if the output also drives a transistor or another amplifier, over which it may come back."""
    pins = [pin for net in nets for pin in circuit.nets[net] if not circuit.part_of(pin).dnp]
    return any(
        kind_of(circuit.part_of(pin)) in ("transistor", "transformer") or inputs.get(pin.id, amplifier) is not amplifier
        for pin in pins
    )


# ------------------------------------------------------------- supplies

def feedback_voltage(circuit: Circuit) -> Report:
    report = Report()
    for found in feedbacks(circuit):
        name = f"{found.part.reference} ({found.part.value})"
        if found.volts is None:
            report.not_checked.append(f"Output voltage of {name}: {found.problem}")
            continue
        # The output may have its name behind a ferrite.
        named, volts = next(((net, volts) for net in joined(circuit, found.output)
                             if (volts := named_voltage(net))), ("", 0.0))
        text = f"{found.resistors()} set {_volts(found.volts)} with a reference of {_volts(found.reference or 0)}"
        if named and abs(found.volts - abs(volts)) > 0.1 * abs(volts):
            report.findings.append(_finding(
                "feedback-voltage", "error",
                f"The divider of {name} sets {_volts(found.volts)}, "
                f"but its output {named} is named after {_volts(volts)}.",
                [text, f"the divider measures {found.output}"
                 + ("" if named == found.output else f", which is joined to {named}")],
                [found.part, *(link.part for link in (*found.top, *found.bottom))], [found.output],
                f"Change the feedback divider of {found.part.reference} so that {named} is {_volts(volts)}.",
            ))
        else:
            report.checked.append(f"Output voltage of {name}: {text} on {found.output}")
    return report


def capacitor_ratings(circuit: Circuit) -> Report:
    report, known = Report(), voltages(circuit)
    fine, unrated = 0, []
    unknown: Dict[str, List[str]] = {}
    for part in circuit.parts.values():
        nets = part.nets()
        if part.dnp or kind_of(part) != "capacitor" or len(nets) != 2:
            continue
        if not any(is_rail(circuit, net) or net in known for net in nets):
            continue
        blind = [net for net in nets if net not in known]
        if blind:
            if is_rail(circuit, blind[0]):
                unknown.setdefault(blind[0], []).append(part.reference)
            continue
        across = abs(known[nets[0]].volts - known[nets[1]].volts)
        if not across:
            continue
        rating, place = rating_of(part)
        if rating is None:
            unrated.append(part.reference)
        elif rating >= 1.2 * across:
            fine += 1
        else:
            over = rating < across
            report.findings.append(_finding(
                "capacitor-voltage", "error" if over else "warning",
                f"{part.reference} ({part.value}) is made for {_volts(rating)} and sits on {_volts(across)}"
                + ("." if over else ", which leaves too little margin."),
                [f"{part.reference} is between {nets[0]} ({_volts(known[nets[0]].volts)}) "
                 f"and {nets[1]} ({_volts(known[nets[1]].volts)})",
                 f"rated {_volts(rating)} by its {place}"],
                [part], [net for net in nets if not is_reference(circuit, net)],
                f"Replace {part.reference} with a capacitor for at least {_volts(_next_rating(1.5 * across))}.",
            ))
    if fine:
        report.checked.append(f"Voltage rating of {_count(fine, 'capacitor')} on supplies")
    if unrated:
        report.not_checked.append(f"Voltage rating of {listed(unrated)}: no rating given")
    for net, references in unknown.items():
        report.not_checked.append(f"Voltage rating of {listed(references, 6)}: the voltage of {net} is not known")
    return report


def _next_rating(volts: float) -> float:
    steps = (4, 6.3, 10, 16, 25, 35, 50, 63, 100, 160, 200, 250, 400, 630)
    return next((step for step in steps if step >= volts), volts)


def missing_decoupling(circuit: Circuit) -> Report:
    report, fine = Report(), set()
    bare: Dict[str, List[Pin]] = {}
    for part in circuit.parts.values():
        if part.dnp or kind_of(part) not in ("ic", "oscillator") or protects(part):
            continue
        for pin in supply_pins(part):
            if is_reference(circuit, pin.net) or pin.kind not in ("power_in", "unspecified"):
                continue
            near = joined(circuit, pin.net, 10)
            if any(capacitors_on(circuit, net) for net in near):
                fine.add(pin.net)
            elif is_rail(circuit, pin.net) and not pins_of(circuit, pin.net, {"source"}):
                bare.setdefault(pin.net, []).append(pin)
    for net, pins in bare.items():
        parts = {pin.part: circuit.part_of(pin) for pin in pins}
        report.findings.append(_finding(
            "missing-decoupling", "warning", f"There is no capacitor on {net}, which supplies {listed(parts)}.",
            [f"{listed(map(shown, pins))} {'is a supply pin' if len(pins) == 1 else 'are supply pins'}",
             f"no placed capacitor on {net}"],
            parts.values(), [net],
            f"Add a 100nF capacitor from {net} to ground next to "
            f"{'each of ' if len(parts) > 1 else ''}{listed(parts)}.",
        ))
    for net in sorted(fine):
        _few_capacitors(circuit, net, report)
    if fine:
        report.checked.append(f"Decoupling: {_count(len(fine), 'supply', 'supplies')} of chips "
                              "with at least one capacitor; "
                              "how close they are to the pins only the board shows")
    return report


def _few_capacitors(circuit: Circuit, net: str, report: Report) -> None:
    """Report a supply with fewer capacitors than chips that take or make it."""
    chips = [
        part for part in circuit.parts_on(net) if kind_of(part) in ("ic", "oscillator") and not protects(part)
        and any(pin.net == net and (pin.kind == "power_out" or pin in supply_pins(part)) for pin in part.pins)
    ]
    near = {part.reference: part for other in joined(circuit, net, 10) for part in capacitors_on(circuit, other)}
    if not is_rail(circuit, net) or len(near) >= len(chips):
        return
    report.findings.append(_finding(
        "shared-decoupling", "note",
        f"{net} has {_count(len(near), 'capacitor')} for {_count(len(chips), 'chip')}, {listed(part.reference for part in chips)}, "
        "so not every chip has its own.",
        [listed(f"{part.reference} ({part.value})" for part in near.values()),
         "right only where two chips are so close that they can share one"],
        chips, [net], f"Give each of {listed(part.reference for part in chips)} a capacitor of its own, 100nF if its datasheet says nothing else.",
    ))


def unfed_supplies(circuit: Circuit) -> Report:
    """Find supplies that only have consumers.

    KiCad reports a supply without a power output too, but a PWR_FLAG silences
    it, and so it does not tell a rail behind a fuse from one nobody feeds.
    """
    report, fine, by_connector = Report(), 0, []
    tree = power_tree(circuit)
    for net, rail in tree.rails.items():
        if not is_rail(circuit, net) or not rail.loads:
            continue
        if rail.feeds:
            if all(feed.kind == "connector" for feed in rail.feeds):
                by_connector.append(f"{net} ({listed((feed.part for feed in rail.feeds), 3)})")
            else:
                fine += 1
            continue
        chips = {pin.part for pin in circuit.nets[net] if pin.part in rail.loads}
        # A chip often brings out a supply it makes inside, only for a capacitor.
        inside = len(chips) == 1 and len({pin.net for pin in supply_pins(circuit.parts[next(iter(chips))])}) > 1
        if inside or any(_may_feed(circuit, pin) for pin in circuit.nets[net]):
            report.not_checked.append(f"Source of {net}: none is certain from the kinds of its pins")
            continue
        volts = rail.voltage.volts if rail.voltage else None
        alike = [other for other, one in tree.rails.items() if other != net and volts and one.voltage and one.feeds
                 and abs(one.voltage.volts - volts) < 0.01 * abs(volts)]
        report.findings.append(_finding(
            "unfed-supply", "warning", f"Nothing feeds {net}, which supplies {listed(rail.loads)}."
            + (f" Maybe it is meant to be {alike[0]}." if alike else ""),
            [f"on {net} are {listed(pin.part for pin in circuit.nets[net])}; none of them is a regulator output, "
             "connector, battery, fuse, diode, inductor or small resistor"],
            [circuit.parts[reference] for reference in rail.loads], [net],
            f"Connect {net} to {alike[0]}." if alike else f"Add the regulator or connector that supplies {net}.",
        ))
    if fine:
        report.checked.append(f"Source of {_count(fine, 'supply', 'supplies')}")
    if by_connector:
        report.checked.append(f"Taken to come in through a connector: {listed(by_connector, 6)}")
    return report


def _may_feed(circuit: Circuit, pin: Pin) -> bool:
    part = circuit.part_of(pin)
    kind = kind_of(part)
    if part.dnp or kind in ("capacitor", "led", "testpoint", "crystal", "mechanical"):
        return False
    if kind == "resistor":
        ohms = value_of(part)
        return ohms is None or ohms <= 100
    if kind in ("ic", "oscillator"):
        return pin.kind not in ("power_in", "input", "no_connect") and pin.kind != "bidirectional"
    return True


def joined_supplies(circuit: Circuit) -> Report:
    report, known, checked = Report(), voltages(circuit), 0
    for part in circuit.parts.values():
        nets = part.nets()
        if part.dnp or len(nets) != 2 or not all(net in known for net in nets):
            continue
        kind = kind_of(part)
        ohms = value_of(part) if kind == "resistor" else 0.0
        if kind not in ("resistor", "ferrite", "fuse", "inductor") or ohms is None or ohms > 0.5:
            continue
        checked += 1
        first, second = (known[net].volts for net in nets)
        if abs(first - second) <= 0.1 * max(abs(first), abs(second)):
            continue
        short = 0.0 in (first, second)
        what = f"{part.reference} ({part.value})"
        report.findings.append(_finding(
            "joined-supplies", "error",
            f"{what} shorts {nets[0] if first else nets[1]} to ground." if short
            else f"{what} joins {nets[0]} and {nets[1]}, which have different voltages.",
            [f"{nets[0]} is {_volts(first)}, {nets[1]} is {_volts(second)}", f"{part.reference} is a {kind}"
             + (f" of {_ohms(ohms)}" if kind == "resistor" else "")],
            [part], nets, f"Remove {part.reference}, or connect it to the supply it is meant for.",
        ))
    if checked:
        report.checked.append(f"Supplies joined by a fuse, ferrite or 0 ohm resistor: {checked}")
    return report


#: Watts a chip resistor of each size takes, for common types.
_POWER = {"01005": 0.03, "0201": 0.05, "0402": 0.063, "0603": 0.1,
          "0805": 0.125, "1206": 0.25, "1210": 0.5, "2010": 0.75, "2512": 1.0}


def resistor_power(circuit: Circuit) -> Report:
    report, known, fine = Report(), voltages(circuit), 0
    for part in circuit.parts.values():
        nets = part.nets()
        if part.dnp or kind_of(part) != "resistor" or len(nets) != 2 or len(part.pins) != 2:
            continue
        if not all(net in known for net in nets):
            continue
        ohms, across = value_of(part), abs(known[nets[0]].volts - known[nets[1]].volts)
        if not ohms or ohms <= 0.5 or not across:
            continue
        watts = across ** 2 / ohms
        given = re.search(r"(\d+(?:\.\d+)?)\s*(m?)W\b",
                          " ".join((part.field_named("Power", "Power Rating"), part.value, part.description)))
        size = chip_size(part)
        rating = float(given[1]) * (1e-3 if given[2] else 1) if given else _POWER.get(size)
        if rating is None:
            if watts > 0.05:
                report.not_checked.append(f"Power in {part.reference}: {format_value(watts, 'W')}, but no rating given")
            continue
        # Without a rating of its own it may be a stronger type of the same size.
        limit = rating if given else 2 * rating
        if watts <= limit:
            fine += 1
            continue
        report.findings.append(_finding(
            "resistor-power", "error" if watts > 2 * limit else "warning",
            f"{part.reference} ({part.value}) turns {format_value(watts, 'W')} into heat, more than it is made for.",
            [f"{_volts(across)} between {nets[0]} and {nets[1]} on {_ohms(ohms)}",
             f"rated {format_value(rating, 'W')}" + ("" if given else f", usual for the size {size}")],
            [part], nets, f"Use a larger value or package for {part.reference}, "
            f"for at least {format_value(2 * watts, 'W', 2)}.",
        ))
    if fine:
        report.checked.append(f"Power in {_count(fine, 'resistor')} between supplies")
    return report


# ------------------------------------------------------- LEDs and diodes

#: Forward voltage at a few milliampere, lowest and highest.
_FORWARD: Tuple[Tuple[str, Tuple[float, float]], ...] = (
    (r"infrared|\bIR\b", (1.0, 1.7)), (r"blue|white|\bUV\b|pink", (2.5, 3.6)), (r"green", (1.8, 3.4)),
    (r"red|orange|yellow|amber", (1.6, 2.4)),
)
#: LEDs with a resistor inside.
_LIMITED_LED = re.compile(r"resistor|\d+\s*V\b.*LED|LED.*\b(5|12|24)\s*V\b", re.IGNORECASE)
_LED_HIGHEST, _LED_LOWEST = 0.03, 50e-6
#: Chips that set the current of an LED themselves.
_LED_DRIVER = re.compile(r"LED[\w\s-]*driver|constant.current", re.IGNORECASE)


def _far_side(circuit: Circuit, net: str, led: Part) -> Tuple[str, float, Optional[Link], List[Pin]]:
    """Follow one side of an LED to where it ends.

    Returns the net, the ohms on the way, the last resistor, and the pins that switch it.
    """
    ohms, last = 0.0, None
    seen = {net}
    while not is_rail(circuit, net) and not is_reference(circuit, net):
        links = [link for link in resistors_on(circuit, net) if link.net not in seen]
        # A pin that is not connected is on no net.
        others = [pin for pin in circuit.nets.get(net, ()) if not circuit.part_of(pin).dnp and pin.part != led.reference
                  and kind_of(circuit.part_of(pin)) not in ("capacitor", "testpoint")
                  and (last is None or pin.part != last.part.reference)]
        if len(links) != 1 or len(others) != 1 or links[0].ohms is None:
            return net, ohms, last, others
        last, net = links[0], links[0].net
        ohms += last.ohms or 0.0
        seen.add(net)
    return net, ohms, last, []


def led_current(circuit: Circuit) -> Report:
    report, known = Report(), voltages(circuit)
    fine, wide, unsure = [], [], []
    for part in circuit.parts.values():
        if part.dnp or kind_of(part) != "led":
            continue
        for anode, cathode in led_poles(part):
            if not anode.net or not cathode.net:
                continue
            high, ohms_a, link_a, drivers_a = _far_side(circuit, anode.net, part)
            low, ohms_k, link_k, drivers_k = _far_side(circuit, cathode.net, part)
            links = [link for link in (link_a, link_k) if link]
            ohms, drivers = ohms_a + ohms_k, drivers_a + drivers_k
            across = _supplied(circuit, high) and _supplied(circuit, low)
            if across or not links and (
                _switched_directly(circuit, high, low, drivers) or _from_a_port(circuit, high, low, drivers)
            ):
                if polarity(circuit, high) == 0 or polarity(circuit, low) == 1 and polarity(circuit, high) != 1:
                    continue  # backwards, which is a rule of its own
                if not links and not _LIMITED_LED.search(described(part)):
                    through = f" through {listed(shown(pin) for pin in drivers)}" if drivers else ""
                    report.findings.append(_finding(
                        "led-current-limit", "error", f"Nothing limits the current through the LED {part.reference}.",
                        [f"{shown(anode)} is on {anode.net}, {shown(cathode)} on {cathode.net}{through}",
                         "no resistor in series"],
                        [part], [anode.net, cathode.net], f"Add a resistor in series with {part.reference}.",
                    ))
                    continue
            supply = _led_supply(circuit, high, low, known, drivers)
            if not links or supply is None or not ohms:
                unsure.append(part.reference)
                continue
            volts, where = supply
            lowest, highest = next((range_ for name, range_ in _FORWARD
                                   if re.search(name, _colour(part), re.IGNORECASE)), (1.0, 3.6))
            # With the values that speak most for the design.
            least, most = max(volts - highest, 0) / ohms, max(volts - lowest, 0) / ohms
            if _LED_LOWEST <= most and least <= _LED_HIGHEST:
                (fine if most <= _LED_HIGHEST else wide).append(part.reference)
                continue
            texts = [f"{listed(f'{link.part.reference} ({link.part.value})' for link in links)} "
                     f"in series, {_ohms(ohms)}",
                     f"{_volts(volts)} {where}, of which the LED takes {_volts(lowest)} to {_volts(highest)}"]
            strong = least > _LED_HIGHEST
            gets = (f"at least {format_value(least, 'A', 2)}, more than small LEDs are made for" if strong
                    else f"at most {format_value(most, 'A', 2)}, too little to be seen")
            report.findings.append(_finding(
                "led-current", "warning", f"The LED {part.reference} gets {gets}.", texts,
                [part, *(link.part for link in links)], [anode.net, cathode.net],
                f"Change {links[0].part.reference} so that {part.reference} gets about 2 mA.",
            ))
    if fine:
        report.checked.append(f"Current of {_count(len(set(fine)), 'LED')}")
    if wide:
        report.not_checked.append(f"Current of the LEDs {listed(wide)}: with these resistors it depends on their "
                                  "forward voltage; name the colour in the value or description")
    if unsure:
        report.not_checked.append(f"Current of the LEDs {listed(unsure)}: "
                                  "what drives them or its voltage is not clear from the schematic")
    return report


def _colour(part: Part) -> str:
    return f"{part.field_named('Color', 'Colour')} {part.value} {part.description} {library_name(part)}"


def _supplied(circuit: Circuit, net: str) -> bool:
    return is_rail(circuit, net) or is_reference(circuit, net)


def _switched_directly(circuit: Circuit, high: str, low: str, drivers: List[Pin]) -> bool:
    """Say if one side is a supply, and the other a MOSFET that connects to a supply without a resistor."""
    if len(drivers) != 1 or not (_supplied(circuit, high) or _supplied(circuit, low)):
        return False
    pin = drivers[0]
    return any(fet.drain.net == pin.net and _supplied(circuit, fet.source.net) for fet in fets(circuit.part_of(pin)))


def _from_a_port(circuit: Circuit, high: str, low: str, drivers: List[Pin]) -> bool:
    """Say if one side is a supply, and the other a port of a microcontroller and nothing else."""
    if len(drivers) != 1 or not (_supplied(circuit, high) or _supplied(circuit, low)):
        return False
    chip = circuit.part_of(drivers[0])
    return kind_of(chip) == "ic" and _is_port(drivers[0]) and not _LED_DRIVER.search(described(chip))


def _led_supply(circuit: Circuit, high: str, low: str, known: Dict[str, Voltage],
                drivers: List[Pin]) -> Optional[Tuple[float, str]]:
    """Return the highest voltage that can be across an LED and its resistor."""
    if high in known and low in known:
        return known[high].volts - known[low].volts, f"between {high} and {low}"
    if high in known and known[high].volts > 0:
        return known[high].volts, f"from {high}, when {listed(map(shown, drivers)) or low} pulls to ground"
    # An output of a chip reaches the supply of that chip.
    if low in known and not known[low].volts and len(drivers) == 1:
        chip = circuit.part_of(drivers[0])
        supplies = {pin.net for pin in supply_pins(chip)} if kind_of(chip) == "ic" else set()
        levels = {known[net].volts if net in known else None for net in supplies}
        if len(levels) == 1 and None not in levels:
            return levels.pop() or 0.0, f"from {shown(drivers[0])}"
    return None


def reversed_parts(circuit: Circuit) -> Report:
    report, known, fine = Report(), voltages(circuit), 0
    below_ground = any(polarity(circuit, net) == -1 for net in circuit.nets)
    for part in circuit.parts.values():
        kind = kind_of(part)
        if part.dnp or kind not in ("capacitor", "diode", "led") or not (ends := poles(part)):
            continue
        plus, minus = ends
        high, low, drivers = plus.net, minus.net, []
        if kind == "led":
            high, _, _, _ = _far_side(circuit, high, part)
            low, _, _, drivers = _far_side(circuit, low, part)
        above, below = (known[net].volts if net in known else None for net in (high, low))
        if above is None or below is None:
            above, below = polarity(circuit, high), polarity(circuit, low)
            # A chip that has no negative supply cannot pull a cathode below ground.
            by_chip = {kind_of(circuit.part_of(pin)) for pin in drivers} == {"ic"}
            if above == 0 and not below_ground and by_chip:
                below = 1
            if above is None or below is None or above == below:
                continue
        if kind == "capacitor":
            wrong, effect = above < below, "it gets the voltage the wrong way round and can burst"
        elif kind == "led":
            wrong, effect = above < below, "it never lights"
        else:
            # Against ground a diode blocks; the other way round it is a short.
            wrong, effect = above > 0 == below or above == 0 > below, "it conducts and shorts the supply"
        if not wrong:
            fine += 1
            continue
        report.findings.append(_finding(
            "reversed-part", "error", f"{part.reference} ({part.value}) is the wrong way round: {effect}.",
            [f"{'plus' if kind == 'capacitor' else 'anode'} {plus.id} on {high}",
             f"{'minus' if kind == 'capacitor' else 'cathode'} {minus.id} on {low}"],
            [part], [plus.net, minus.net], f"Turn {part.reference} around.",
        ))
    if fine:
        report.checked.append(f"Direction of polarised capacitors, diodes and LEDs on supplies: {fine}")
    return report


# -------------------------------------------------------------- crystals

#: Chips without load capacitors inside, so that they must be on the board.
_NEEDS_LOAD = re.compile(r"ATmega\d+[AP]*|ATtiny|STM32[FGHL]\d|RP20\d\d|RP2350|PIC(1|2|3)\d|"
                         r"W5[15]00|ENC28J60|LAN87\d\d|MCP251\d", re.I)
_STRAY = (2e-12, 7e-12)


def crystal_load(circuit: Circuit) -> Report:
    report = Report()
    for part in circuit.parts.values():
        if part.dnp or kind_of(part) != "crystal":
            continue
        nets = [net for net in part.nets() if not is_reference(circuit, net) and not is_rail(circuit, net)]
        if len(nets) != 2:
            report.not_checked.append(f"Load capacitors of {part.reference}: it is not connected on two sides")
            continue
        name = f"{part.reference} ({part.value})"
        # A resistor in series with the output of the oscillator is usual.
        sides = [[(cap, value_of(cap)) for near in _crystal_side(circuit, net, nets)
                  for cap in capacitors_on(circuit, near)
                  if is_reference(circuit, cap.other_net(near))] for net in nets]
        chips = devices(circuit, [near for net in nets for near in _crystal_side(circuit, net, nets)])
        chip = chips[0] if chips else None
        if not any(sides):
            if chip and _NEEDS_LOAD.search(described(chip)):
                report.findings.append(_finding(
                    "crystal-load", "warning", f"The crystal {name} has no load capacitors.",
                    [f"no capacitor to ground on {nets[0]} or {nets[1]}",
                     f"{chip.reference} ({chip.value}) has none inside"],
                    [part, chip], nets, f"Add a load capacitor from each side of {part.reference} "
                    "to ground, by its datasheet.",
                ))
            else:
                report.not_checked.append(f"Load capacitors of {name}: none on the board; "
                                          f"right only if {chip.reference if chip else 'the chip'} has them inside")
            continue
        if not all(sides):
            if len(pins_of(circuit, nets[0], {"ic"})) + len(pins_of(circuit, nets[1], {"ic"})) < 2:
                report.not_checked.append(f"Load capacitors of {name}: it is not between two pins of a chip")
                continue
            there, bare = (0, 1) if sides[0] else (1, 0)
            report.findings.append(_finding(
                "crystal-load", "warning", f"The crystal {name} has a load capacitor on one side only.",
                [f"{sides[there][0][0].reference} ({sides[there][0][0].value}) on {nets[there]}",
                 f"none on {nets[bare]}"],
                [part, sides[there][0][0]], nets, f"Add the same capacitor from {nets[bare]} to ground.",
            ))
            continue
        caps = [cap for side in sides for cap, _ in side]
        if any(value is None for side in sides for _, value in side):
            report.not_checked.append(f"Load capacitors of {name}: "
                                      f"the values of {listed(cap.reference for cap in caps)} could not be read")
            continue
        _crystal_value(circuit, part, nets, caps, [sum(value or 0 for _, value in side) for side in sides], report)
    return report


def _crystal_side(circuit: Circuit, net: str, both: List[str]) -> List[str]:
    return [near for near in joined(circuit, net, 2200)
            if near == net or near not in both and not _supplied(circuit, near)]


def _crystal_value(circuit: Circuit, part: Part, nets: List[str], caps: List[Part],
                   values: List[float], report: Report) -> None:
    name = f"{part.reference} ({part.value})"
    texts = [f"{cap.reference} ({cap.value})" for cap in caps]
    if max(values) > 1.6 * min(values):
        report.findings.append(_finding(
            "crystal-load", "warning", f"The load capacitors of {name} differ: "
            f"{format_value(values[0], 'F')} and {format_value(values[1], 'F')}.",
            texts, [part, *caps], nets, f"Use the same value for {listed(cap.reference for cap in caps)}.",
        ))
        return
    series = values[0] * values[1] / sum(values)
    low, high = series + _STRAY[0], series + _STRAY[1]
    load = f"{format_value(low, 'F')} to {format_value(high, 'F')}"
    text = f"{listed(texts)} make {load} with 2 to 7 pF of wiring and pins"
    wanted = _crystal_wants(part)
    if wanted is None:
        report.checked.append(f"Load capacitors of {name}: {text}")
        report.not_checked.append(f"Load of {name} against its datasheet: add the load capacitance as a field CL")
    elif wanted[0] > 1.25 * high or wanted[1] < 0.75 * low:
        aim = 2 * (sum(wanted) / 2 - sum(_STRAY) / 2)
        report.findings.append(_finding(
            "crystal-load", "warning", f"The crystal {name} is made for a load of {format_value(wanted[0], 'F')}"
            f"{'' if wanted[0] == wanted[1] else ' to ' + format_value(wanted[1], 'F')}, "
            f"but gets {load}.",
            [text], [part, *caps], nets,
            f"Change {listed(cap.reference for cap in caps)} to about {format_value(max(aim, 1e-12), 'F', 2)}.",
        ))
    else:
        report.checked.append(f"Load capacitors of {name}: {text}, and it is made for {format_value(wanted[0], 'F')}")


def _crystal_wants(part: Part) -> Optional[Tuple[float, float]]:
    """Return the load capacitance a crystal is made for, as a range."""
    given = part.field_named("CL", "Load Capacitance", "Load", "C Load", "CLoad")
    for text in (given, part.value, part.description, part.field_named("Part Description", "Characteristics")):
        if match := re.search(r"(\d+(?:\.\d+)?)(?:\s*-\s*(\d+(?:\.\d+)?))?\s*pF", text, re.IGNORECASE):
            return float(match[1]) * 1e-12, float(match[2] or match[1]) * 1e-12
    bare = parse_value(given)
    if bare:  # "18" means 18 pF, "18p" is read as it stands
        return (bare, bare) if bare < 1 else (bare * 1e-12, bare * 1e-12)
    return None


# ---------------------------------------------------------------- USB-C

def usb_c_resistors(circuit: Circuit) -> Report:
    report = Report()
    for part in circuit.parts.values():
        lines = {name: pin for pin in part.pins for name in pin_names(pin) if name in ("CC1", "CC2")}
        if part.dnp or kind_of(part) != "connector" or len(lines) != 2:
            continue
        cc1, cc2 = lines["CC1"], lines["CC2"]
        name = f"{part.reference} ({part.value})"
        fix = f"Give CC1 and CC2 of {part.reference} a 5.1k resistor to ground each."
        if cc1.net and cc1.net == cc2.net:
            report.findings.append(_finding(
                "usb-c-cc", "error", f"CC1 and CC2 of the USB-C socket {name} are connected to each other.",
                [f"{shown(cc1)} and {shown(cc2)} are both on {cc1.net}",
                 "with an e-marked cable the charger then gives no power"],
                [part], [cc1.net], fix,
            ))
            continue
        states = [_cc_state(circuit, pin) for pin in (cc1, cc2)]
        if any(state == "chip" for state, _ in states):
            report.checked.append(f"USB-C socket {name}: CC1 and CC2 go to a chip")
        elif any(state == "unclear" for state, _ in states):
            report.not_checked.append(f"USB-C socket {name}: "
                                      f"{next(text for state, text in states if state == 'unclear')}")
        elif all(state == "none" for state, _ in states):
            report.findings.append(_finding(
                "usb-c-cc", "warning",
                f"The USB-C socket {name} has no resistors on CC1 and CC2, "
                "so a USB-C charger gives it no power.",
                [text for _, text in states], [part], [pin.net for pin in (cc1, cc2) if pin.net], fix,
            ))
        elif any(state != "ok" for state, _ in states):
            report.findings.append(_finding(
                "usb-c-cc", "error", f"CC1 and CC2 of the USB-C socket {name} do not both have the right resistor.",
                [text for _, text in states], [part], [pin.net for pin in (cc1, cc2) if pin.net], fix,
            ))
        else:
            report.checked.append(f"USB-C socket {name}: {states[0][1]}; {states[1][1]}")
    return report


def _cc_state(circuit: Circuit, pin: Pin) -> Tuple[str, str]:
    """Return ``"ok"``, ``"wrong"``, ``"none"``, ``"chip"`` or ``"unclear"`` for a CC pin, and what is on it."""
    if not pin.net:
        return "none", f"{shown(pin)} is not connected"
    line = joined(circuit, pin.net, 100)
    links = [link for net in line for link in resistors_on(circuit, net) if link.net not in line]
    if any(not protects(chip) for chip in devices(circuit, line)):
        return "chip", ""
    down = [link for link in links if is_reference(circuit, link.net)]
    up = [link for link in links if rail_behind(circuit, link.net)]
    if len(links) != len(down) + len(up) or any(link.ohms is None for link in links):
        return "unclear", f"what is on {shown(pin)} is not clear"
    if len(down) == 1 and not up:
        right = 0.8 * 5100 <= (down[0].ohms or 0) <= 1.2 * 5100
        return "ok" if right else "wrong", f"{shown(pin)} has {down[0]}" + ("" if right else ", not 5.1k")
    if up and not down:  # a socket that gives power
        right = any(0.8 * rp <= (up[0].ohms or 0) <= 1.2 * rp for rp in (56e3, 22e3, 10e3, 36e3, 12e3, 4700))
        return "ok" if right else "wrong", f"{shown(pin)} has {up[0]}"
    if links:
        return "wrong", f"{shown(pin)} has {listed(map(str, links))}"
    if any(kind_of(p) in ("transistor", "other", "connector")
           for net in line for p in circuit.parts_on(net) if p.reference != pin.part):
        return "unclear", f"what is on {shown(pin)} is not clear"
    return "none", f"{shown(pin)} is on {pin.net} without a resistor"


# --------------------------------------------------------------- MOSFETs

def mosfet_gates(circuit: Circuit) -> Report:
    report, fine, unsure = Report(), 0, []
    # Many equal channels are one problem: grouped by what is wrong, the type, and where the source is.
    wrong: Dict[Tuple[str, str, str], List[Tuple[Fet, List[Pin]]]] = {}
    for part in circuit.parts.values():
        if part.dnp or kind_of(part) not in ("transistor", "ic"):
            continue
        for fet in fets(part):
            if not fet.gate.net:
                continue  # KiCad reports an unconnected pin
            state, drivers = _gate_state(circuit, fet)
            if state == "ok":
                fine += 1
            elif state == "unclear":
                unsure.append(fet.gate.id)
            else:
                wrong.setdefault((state, part.lib_id, fet.source.net), []).append((fet, drivers))
    for (state, _, source), found in wrong.items():
        parts = [fet.part for fet, _ in found]
        who = listed(part.reference for part in parts)
        names = listed((shown(pin) for _, pins in found for pin in pins), 3)
        many = len(found) > 1
        gate, verb = (f"The gates of {who}", "are") if many else (f"The gate of {who}", "is")
        message = {
            "never released": f"{gate} can only be pulled one way, by {names}, so it cannot switch back.",
            "open": f"Nothing drives {gate[0].lower()}{gate[1:]}.",
            "floats": f"{gate} {verb} floating as long as {names} {verb} not driven, "
                      "for example during reset.",
        }[state]
        up = is_rail(circuit, source)
        report.findings.append(_finding(
            "mosfet-gate", "error" if state == "never released" else "warning", message,
            [f"{shown(fet.gate)} is on {fet.gate.net} with {listed(map(shown, pins)) or 'no other active part'}, "
             "no resistor to a supply or ground" for fet, pins in found[:6]],
            [*parts, *(circuit.part_of(pin) for _, pins in found for pin in pins)], [fet.gate.net for fet, _ in found],
            f"Add a 100k pull-{'up' if up else 'down'} resistor from {'each' if many else 'the'} gate of {who} "
            f"to {source or 'its source'}.",
        ))
    if fine:
        report.checked.append(f"Gates of {_count(fine, 'MOSFET')}")
    if unsure:
        report.not_checked.append(f"Level of the gates {listed(unsure)}: "
                                  "driven from somewhere the schematic does not make clear")
    return report


def _gate_state(circuit: Circuit, fet: Fet) -> Tuple[str, List[Pin]]:
    line = joined(circuit, fet.gate.net, 10_000)
    if any(_supplied(circuit, net) for net in line):
        return "ok", []
    links = [link for net in line for link in resistors_on(circuit, net) if link.net not in line]
    if links:
        return "ok", []
    pins = [pin for net in line for pin in circuit.nets[net] if not circuit.part_of(pin).dnp and pin != fet.gate]
    active = [pin for pin in pins if kind_of(circuit.part_of(pin))
              not in ("resistor", "capacitor", "testpoint", "ferrite", "jumper")
              and not _is_gate(circuit, pin)]
    if not active:
        return "open", []
    kinds = {kind_of(circuit.part_of(pin)) for pin in active}
    if kinds == {"transistor"}:
        # One transistor that connects to a supply can pull, but not let go.
        if len(active) == 1 and _pulls_one_way(circuit, active[0]):
            return "never released", active
        return "unclear", active
    if kinds != {"ic"}:
        return "unclear", active
    if any(pin.kind in ("output", "power_out") or pin.kind == "tri_state" and _always_on(circuit, pin)
           for pin in active):
        return "ok", active
    if all(pin.kind == "open_collector" for pin in active):
        return "never released", active
    if all(pin.kind in ("bidirectional", "tri_state") or _is_port(pin) for pin in active):
        return "floats", active
    return "unclear", active


def _always_on(circuit: Circuit, pin: Pin) -> bool:
    """Say if the outputs of a logic chip are enabled for good."""
    enables = [other for other in circuit.part_of(pin).pins
               if any(re.search(r"OE|^\dG$|^G$", name) for name in pin_names(other))]
    return bool(enables) and all(_supplied(circuit, other.net) for other in enables)


def _is_port(pin: Pin) -> bool:
    """Say if a pin is a port of a microcontroller, which is an input until the program sets it."""
    return any(re.fullmatch(r"(GP)?IO_?\d+|P[A-K]_?\d+|P\d\.\d+|GP\d+|D\d+", name) for name in pin_names(pin))


def _is_gate(circuit: Circuit, pin: Pin) -> bool:
    return any(fet.gate == pin for fet in fets(circuit.part_of(pin)))


def _pulls_one_way(circuit: Circuit, pin: Pin) -> bool:
    part = circuit.part_of(pin)
    ends = [fet.source.net for fet in fets(part) if fet.drain == pin]
    if not ends and len(part.pins) == 3 and pin_name(pin) == "C":
        ends = [other.net for other in part.pins if pin_name(other) == "E"]
    return bool(ends) and _supplied(circuit, ends[0])


# -------------------------------------------------------------- references

def same_reference(circuit: Circuit) -> Report:
    """Find parts that share a reference.  Whatever else is found about them is not to be trusted."""
    report = Report()
    shared = [part for part in circuit.parts.values() if part.shared_by > 1]
    if shared:
        names = ", ".join(f"{part.reference} ({part.shared_by} parts)" for part in shared)
        report.findings.append(_finding(
            "same-reference", "error", f"Several parts have the same reference: {names}.",
            ["Here and on the board they count as one part, so other results about them can be wrong."], shared, [],
            "Give each of them a number of its own.",
        ))
    return report


# ----------------------------------------------------------- part numbers

def part_numbers(circuit: Circuit) -> Report:
    report = Report()
    by_number: Dict[str, List[Part]] = {}
    for part in circuit.parts.values():
        number = part_number(part)
        # Something like "~", "TBD" or "n/a" is no part number.
        if len(number) < 5 or not any(char.isdigit() for char in number):
            continue
        if kind_of(part) in ("resistor", "capacitor", "inductor", "ferrite", "crystal"):
            by_number.setdefault(number.upper(), []).append(part)
    for number, parts in by_number.items():
        values: Dict[float, List[Part]] = {}
        for part in parts:
            value = value_of(part)
            if value is not None:
                values.setdefault(float(f"{value:.4g}"), []).append(part)
        if len(values) < 2:
            continue
        groups = [f"{listed((part.reference for part in same), 6)}: {same[0].value}" for same in values.values()]
        report.findings.append(_finding(
            "part-number-values", "error",
            f"Parts with the same part number {part_number(parts[0])} have different values.",
            groups, [part for same in values.values() for part in same], [],
            "Correct the part number or the value of "
            f"{listed((part.reference for part in min(values.values(), key=len)), 6)}.",
        ))
    if by_number:
        report.checked.append(f"Values against part numbers: {_count(len(by_number), 'part number')}")
    return report


# ----------------------------------------------------------------- all

Rule = Callable[[Circuit], Report]

#: Every rule, by what it is about.
RULES: Tuple[Tuple[str, Rule], ...] = (
    ("references", same_reference),
    ("I²C pull-ups", i2c_pull_ups),
    ("open-drain outputs", open_drain_pull_ups),
    ("enable, reset and boot pins", floating_control_pins),
    ("chips that are switched off", switched_off),
    ("feedback of amplifiers", amplifier_feedback),
    ("output voltage of regulators", feedback_voltage),
    ("voltage rating of capacitors", capacitor_ratings),
    ("decoupling", missing_decoupling),
    ("source of supplies", unfed_supplies),
    ("joined supplies", joined_supplies),
    ("power in resistors", resistor_power),
    ("LED current", led_current),
    ("direction of polarised parts", reversed_parts),
    ("crystals", crystal_load),
    ("USB-C sockets", usb_c_resistors),
    ("MOSFET gates", mosfet_gates),
    ("part numbers", part_numbers),
    ("access for a programmer", programming_access),
    ("test points", measuring_points),
)


def new_findings(before: Report, after: Report, circuit: Circuit, renamed: Mapping[str, str] = MappingProxyType({})) -> List[Finding]:
    """Return the errors and warnings of *after*, a check of *circuit*, that a change brought about.

    A net or a part that only got another name has the same problem as before.
    *renamed* has the references that parts have now by the ones they had.  Of
    several that were called the same, the rules knew only one.
    """
    was = [replace(one, references=tuple(renamed.get(name, name) for name in one.references)) for one in before.findings]
    known = {finding.id for finding in was}
    parts = {(finding.rule, frozenset(finding.references)) for finding in was if finding.references}
    gone = {
        (finding.rule, frozenset(finding.nets)) for finding in was
        if finding.nets and not any(reference in circuit.parts for reference in finding.references)
    }
    shared = {now: plain for old, now in renamed.items() if (plain := reference_of(old)) != old}
    return [
        finding for finding in after.sorted_findings()
        if finding.severity != "note" and finding.id not in known
        and (finding.rule, frozenset(finding.references)) not in parts and (finding.rule, frozenset(finding.nets)) not in gone
        and (finding.rule, frozenset(shared.get(name, name) for name in finding.references)) not in parts
    ]


def check_circuit(circuit: Circuit) -> Report:
    """Run every rule on *circuit*."""
    report, idle = Report(), []
    for title, rule in RULES:
        try:
            found = rule(circuit)
        except Exception:  # one broken rule must not hide what the others found
            logger.exception("The rule for %s failed", title)
            report.not_checked.append(f"{title[0].upper()}{title[1:]}: this check failed with an error in KiAssist")
            continue
        if not (found.findings or found.checked or found.not_checked):
            idle.append(title)
        report.add(found)
    if idle:
        report.checked.append(f"Nothing in this design to check for: {', '.join(idle)}")
    return report
