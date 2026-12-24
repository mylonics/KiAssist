"""Which part makes which supply from which, and what hangs on it.

The schematic does not say in which direction power flows through a fuse or a
connector.  What follows from the kind of a pin or from a part number is
certain; the rest is marked as a guess, for a reader to confirm.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from .circuit import Circuit, Part, Pin
from .kinds import (
    Link, capacitors_on, described, fets, in_series, is_powered, is_rail, is_reference, joined, kind_of,
    library_name, named_voltage, parallel, part_number, passes, pin_name, pin_names, poles, rail_behind,
    resistors_on, shown, supply_pins, value_of,
)
from .values import format_value

# -------------------------------------------------------- output voltages

#: Reference voltage of adjustable regulators, by the start of their part number.
#: Only what a datasheet says: a wrong number here is a false error in a review.
_REFERENCES: Tuple[Tuple[str, float], ...] = (
    (r"LM25(76|96)", 1.23), (r"XL(6009|4015)", 1.25), (r"MC3[34]063", 1.25), (r"TPS54(30|31|50)(?!\d)", 1.221),
    (r"TPS54331", 0.8), (r"TPS54(160|260|340|360)", 0.8), (r"TPS54[23]02", 0.596), (r"TPS56320[18]", 0.768),
    (r"TPS564247", 0.6), (r"TPS62125", 0.808), (r"TPS621[36]0", 0.8), (r"TPS6290[23]", 0.6), (r"TLV62569", 0.6),
    (r"TPS63020", 0.5), (r"TPS61023", 0.595), (r"TPS74801", 0.8), (r"MP1584", 0.8), (r"MP2307", 0.925),
    (r"AP6320[01]", 0.8), (r"AP3441", 0.6), (r"MT3608", 0.6), (r"SY8089", 0.6), (r"SIC431", 0.6), (r"LMR33630", 1.0),
)
#: The same for regulators that keep the reference between output and adjust pin.
_FLOATING: Tuple[Tuple[str, float], ...] = (
    (r"LM[123]?(317|338|350)", 1.25), (r"(LM|LD|AMS|AZ|AP|NCP|TLV|LT|REG|SPX|UZ|TS)1117", 1.25),
    (r"L[MT]108[3-6]", 1.25),
)


def reference_voltage(part: Part) -> Optional[Tuple[float, bool]]:
    """Return the reference voltage of a regulator, and if it sits on top of the adjust pin."""
    for text in (part_number(part), part.value, library_name(part)):
        for table, floating in ((_REFERENCES, False), (_FLOATING, True)):
            for pattern, volts in table:
                if re.match(pattern, text.strip(), re.IGNORECASE):
                    return volts, floating
    return None


@dataclass(frozen=True)
class Feedback:
    """The resistors that set the output voltage of a regulator."""

    part: Part
    pin: Pin
    output: str  #: the net the divider measures
    top: Tuple[Link, ...]
    bottom: Tuple[Link, ...]
    reference: Optional[float] = None
    volts: Optional[float] = None  #: what they set, or ``None``
    problem: str = ""  #: why that is not known

    def resistors(self) -> str:
        return " and ".join(f"{link.part.reference} ({link.part.value})" for link in (*self.top, *self.bottom))


_FEEDBACK_PIN = re.compile(r"V?FB\d?|V?ADJ\d?|FB_*[A-Z]")


def feedback_of(circuit: Circuit, part: Part) -> List[Feedback]:
    """Return the output voltage dividers of a regulator."""
    found, known = [], reference_voltage(part)
    for pin in part.pins:
        # VSENSE is the feedback of some regulators, and senses a current in other chips.
        names = _FEEDBACK_PIN if known is None else re.compile(rf"{_FEEDBACK_PIN.pattern}|V(SENSE|SNS)")
        if not pin.net or not any(names.fullmatch(name) for name in pin_names(pin)):
            continue
        links = [in_series(circuit, link, pin.net) for link in resistors_on(circuit, pin.net)]
        # A resistor into a capacitor compensates the loop and sets no voltage.
        links = [link for link in links if not link.net or not _only_capacitors(circuit, link)]
        bottom = tuple(link for link in links if is_reference(circuit, link.net))
        top = tuple(link for link in links if link not in bottom)
        outputs = {link.net for link in top}
        if not (top and bottom) or is_rail(circuit, pin.net):
            continue
        output = top[0].net
        top_ohms, bottom_ohms = parallel(top), parallel(bottom)
        extra = [p for p in circuit.parts_on(pin.net)
                 if p is not part and kind_of(p) in ("transistor", "potentiometer", "ic")]
        problem, volts = "", None
        if len(outputs) > 1:
            problem = f"{shown(pin)} has resistors to more than one net: {', '.join(sorted(map(str, outputs)))}"
        elif extra:
            problem = f"{extra[0].reference} also acts on {shown(pin)}"
        elif top_ohms is None or bottom_ohms is None:
            problem = f"the value of {_unreadable((*top, *bottom))} could not be read"
        elif known is None:
            problem = f"the reference voltage of {part.value or part.reference} is not known here"
        else:
            reference, floating = known
            ratio = bottom_ohms / top_ohms if floating else top_ohms / bottom_ohms
            volts = reference * (1 + ratio)
        found.append(Feedback(part, pin, output, top, bottom, known[0] if known else None, volts, problem))
    return found


def _only_capacitors(circuit: Circuit, link: Link) -> bool:
    kinds = {kind_of(circuit.part_of(pin)) for pin in circuit.nets[link.net] if pin.part != link.part.reference}
    if is_rail(circuit, link.net) or is_reference(circuit, link.net):
        return False
    return not kinds or kinds == {"capacitor"}


def _unreadable(links: Iterable[Link]) -> str:
    return " and ".join(link.part.reference for link in links if not link.ohms) or "a resistor"


def feedbacks(circuit: Circuit) -> List[Feedback]:
    """Return every output voltage divider in the design."""
    return [found for part in circuit.parts.values() if not part.dnp and kind_of(part) == "ic"
            for found in feedback_of(circuit, part)]


@dataclass(frozen=True)
class Voltage:
    """The voltage of a supply, and how it is known."""

    volts: float
    source: str
    certain: bool = True


def voltages(circuit: Circuit) -> Dict[str, Voltage]:
    """Return the voltage of every net where the schematic tells it for certain."""
    found: Dict[str, Voltage] = {}
    for net in circuit.nets:
        volts = named_voltage(net)
        if volts is not None:
            found[net] = Voltage(volts, "its name")
        elif is_reference(circuit, net):
            found[net] = Voltage(0.0, "its name")
    for feedback in feedbacks(circuit):
        if feedback.volts is not None:
            reference = format_value(feedback.reference or 0, "V")
            text = f"{feedback.resistors()} at {feedback.part.reference}, reference {reference}"
            found.setdefault(feedback.output, Voltage(feedback.volts, text))
    for net, known in list(found.items()):
        if known.volts:
            for other in joined(circuit, net):
                if other not in found:
                    found[other] = Voltage(known.volts, f"joined to {net}")
    return found


# -------------------------------------------------------------- the tree


@dataclass(frozen=True)
class Feed:
    """One part that brings power to a supply."""

    part: str
    value: str
    kind: str  #: ``"regulator"``, ``"switch"``, ``"diode"``, ``"connector"``, ``"ferrite"`` ...
    #: The nets it takes the power from; empty for a connector or battery.  With
    #: more than one the schematic does not say which of them it is.
    sources: Tuple[str, ...]
    certain: bool  #: that it feeds this supply
    why: str

    def to_dict(self) -> Dict[str, Any]:
        return {"part": self.part, "value": self.value, "kind": self.kind, "from": list(self.sources),
                "from_certain": len(self.sources) < 2, "certain": self.certain, "why": self.why}


@dataclass
class Rail:
    """One supply."""

    net: str
    voltage: Optional[Voltage] = None
    feeds: List[Feed] = field(default_factory=list)
    #: The pins that take power from it, by part.
    loads: Dict[str, List[str]] = field(default_factory=dict)
    #: The connectors where it leaves the board, as far as they do not feed it.
    connectors: List[str] = field(default_factory=list)
    capacitance: float = 0.0  #: of all capacitors to ground, in farad
    capacitors: List[str] = field(default_factory=list)
    #: Capacitors that are not counted, since their value cannot be read.
    unread: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "net": self.net,
            "volts": round(self.voltage.volts, 3) if self.voltage else None,
            "volts_from": self.voltage.source if self.voltage else "",
            "volts_certain": bool(self.voltage and self.voltage.certain),
            "feeds": [feed.to_dict() for feed in self.feeds],
            "loads": [{"part": part, "pins": pins} for part, pins in self.loads.items()],
            "connectors": self.connectors,
            "capacitance": self.capacitance,
            "capacitance_text": format_value(self.capacitance, "F"),
            "capacitors": self.capacitors,
            "capacitors_without_value": self.unread,
        }


@dataclass
class PowerTree:
    """All supplies of a design."""

    rails: Dict[str, Rail] = field(default_factory=dict)

    def unfed(self) -> List[str]:
        """Return the supplies for which no source was found."""
        return [rail.net for rail in self.rails.values() if not rail.feeds]

    def to_dict(self) -> Dict[str, Any]:
        return {"rails": [rail.to_dict() for rail in self.rails.values()], "without_source": self.unfed()}


#: Pins an inductor is connected to in a switching regulator.
_SWITCH_PIN = re.compile(r"V?SW\d?|LX\d?|PH(ASE)?\d?|SW_?[A-D]|PHASE_[A-D]|L[12]")
_INPUT_PIN = re.compile(r"[PA]?V?IN\d?|[PA]?VIN_?[A-D]?|VI|V\+|VLDOIN|D")
_OUTPUT_PIN = re.compile(r"V?OUT\d?|VO\d?|VOUT_?[A-D]|VO_LDO")
_SAME_VOLTAGE = re.compile(r"load switch|power switch|distribution|ideal diode|high[- ]side|power mux|"
                           r"eFuse|OR-?ing", re.I)
_INLET = re.compile(r"USB|Barrel|Jack|Battery|DC-0|Screw_Terminal", re.IGNORECASE)


@dataclass(frozen=True)
class _Path:
    """A part that lets power through from one net to another."""

    part: Part
    kind: str
    a: str
    b: str
    one_way: bool = False  #: only from *a* to *b*


def _paths(circuit: Circuit) -> List[_Path]:
    found = []
    for part in circuit.parts.values():
        kind, nets = kind_of(part), part.nets()
        if part.dnp or len(nets) < 2:
            continue
        if kind == "diode":
            ends = poles(part)
            if ends and ends[0].net and ends[1].net:
                found.append(_Path(part, kind, ends[0].net, ends[1].net, True))
        elif kind == "transistor":
            found += [_Path(part, "transistor", fet.source.net, fet.drain.net) for fet in fets(part)]
        elif len(nets) == 2 and (kind == "switch" or passes(part, 1.0)):
            found.append(_Path(part, kind, *nets))
    return [path for path in found if path.a != path.b and path.a and path.b
            and not is_reference(circuit, path.a) and not is_reference(circuit, path.b)]


def _inputs(circuit: Circuit, part: Part, output: str) -> Tuple[str, ...]:
    """Return the nets *part* takes its power from to make *output*."""
    made = {output, *(pin.net for pin in part.pins if pin.kind == "power_out")}

    def nets(pins: Iterable[Pin]) -> Tuple[str, ...]:
        return tuple(dict.fromkeys(p.net for p in pins
                                   if p.net and p.net not in made and not is_reference(circuit, p.net)))

    named = nets(pin for pin in part.pins if any(_INPUT_PIN.fullmatch(name) for name in pin_names(pin)))
    return named or nets(supply_pins(part))


def _outputs(circuit: Circuit, part: Part, dividers: Dict[str, Set[str]]) -> Dict[str, Tuple[bool, str]]:
    """Return the supplies an IC makes: if that is certain, and why."""
    found: Dict[str, Tuple[bool, str]] = {}
    sensed = {pin.net for pin in part.pins} | dividers.get(part.reference, set())
    for pin in part.pins:
        if not pin.net or is_reference(circuit, pin.net):
            continue
        names = pin_names(pin)
        if any(_SWITCH_PIN.fullmatch(name) for name in names):
            for coil in circuit.parts_on(pin.net):
                other = coil.other_net(pin.net)
                if kind_of(coil) not in ("inductor", "ferrite") or not other or is_reference(circuit, other):
                    continue
                if other in _inputs(circuit, part, ""):  # steps up, through a diode if not inside
                    found.update((ends[1].net, (True, f"{shown(pin)} through {diode.reference}"))
                                 for diode in circuit.parts_on(pin.net) if kind_of(diode) == "diode"
                                 and (ends := poles(diode)) and ends[0].net == pin.net and ends[1].net != other)
                elif not any(_SWITCH_PIN.fullmatch(name) for p in part.pins if p.net == other for name in pin_names(p)):
                    found[other] = (other in sensed, f"{shown(pin)} through {coil.reference}")
        elif pin.kind == "power_out":
            found.setdefault(pin.net, (True, f"{shown(pin)} is a power output"))
        elif any(_OUTPUT_PIN.fullmatch(name) for name in names) and pin.net not in found:
            if _takes_power(circuit, pin.net, part) and _inputs(circuit, part, pin.net):
                found[pin.net] = (False, f"{shown(pin)} is an output by its name")
    # An output that feeds the part itself is only measured there.
    return {net: why for net, why in found.items() if _inputs(circuit, part, net)}


def _takes_power(circuit: Circuit, net: str, besides: Part) -> bool:
    if rail_behind(circuit, net):
        return True
    return bool(capacitors_on(circuit, net)) and any(
        pin.kind == "power_in" and pin.part != besides.reference for pin in circuit.nets[net])


def _power_nets(circuit: Circuit, paths: List[_Path], known: Set[str]) -> Set[str]:
    """Return *known* and the nets between them and where power comes in."""
    beside: Dict[str, Set[str]] = {}
    for path in paths:
        if path.kind in ("fuse", "ferrite", "diode", "transistor", "switch", "inductor"):
            beside.setdefault(path.a, set()).add(path.b)
            beside.setdefault(path.b, set()).add(path.a)
    found = set(known)
    for start in known:
        for first in beside.get(start, ()):
            if first in found:
                continue
            group, waiting, reached = {first}, [first], set()
            while waiting:
                for other in beside.get(waiting.pop(), ()):
                    if other in known:
                        reached.add(other)
                    elif other not in group:
                        group.add(other)
                        waiting.append(other)
            inlet = any(kind_of(part) in ("connector", "battery", "source", "other")
                        for net in group for part in circuit.parts_on(net))
            if inlet or len(reached) > 1:
                found |= group
    return found


def power_tree(circuit: Circuit) -> PowerTree:
    """Return the supplies of a design, with what makes, loads and buffers them."""
    known = voltages(circuit)
    dividers: Dict[str, Set[str]] = {}
    for feedback in feedbacks(circuit):
        dividers.setdefault(feedback.part.reference, set()).add(feedback.output)

    ics = [part for part in circuit.parts.values() if is_powered(part) and not part.dnp]
    made = {part.reference: _outputs(circuit, part, dividers) for part in ics}
    nets = {net for net in circuit.nets if is_rail(circuit, net)}
    nets |= {net for outputs in made.values() for net in outputs}
    nets |= {pin.net for part in ics for pin in supply_pins(part) if not is_reference(circuit, pin.net)}
    nets |= {source for part in ics for net in made[part.reference] for source in _inputs(circuit, part, net)}
    # The switching node of a regulator is not a supply.
    nets -= {pin.net for part in ics if made[part.reference] for pin in part.pins
             if any(_SWITCH_PIN.fullmatch(name) for name in pin_names(pin)) and not is_rail(circuit, pin.net)}
    paths = _paths(circuit)
    nets = _power_nets(circuit, paths, nets)

    rails = {net: Rail(net, known.get(net)) for net in sorted(nets)}
    for part in ics:
        for net, (certain, why) in made[part.reference].items():
            if net in rails:
                if rails[net].voltage is None:
                    rails[net].voltage = _fixed_output(part)
                sources = _inputs(circuit, part, net)
                kind = _kind_of_source(part, rails[net], [rails[source] for source in sources if source in rails])
                rails[net].feeds.append(Feed(part.reference, part.value, kind, sources, certain, why))
    _add_other_feeds(circuit, rails, [path for path in paths if path.a in rails and path.b in rails])
    for rail in rails.values():
        _add_loads(circuit, rail)
    return PowerTree(rails)


def _kind_of_source(part: Part, output: Rail, inputs: List[Rail]) -> str:
    names = {name for pin in part.pins for name in pin_names(pin)}
    if any(name in ("+", "IN+", "+IN") for name in names):
        return "amplifier"
    volts = {rail.voltage.volts for rail in inputs if rail.voltage}
    if output.voltage and volts == {output.voltage.volts}:
        return "switch"
    if _SAME_VOLTAGE.search(described(part)) or {"D", "S"} <= names:
        return "switch"
    return "regulator"


def _upstream(rails: Dict[str, Rail], net: str) -> Set[str]:
    """Return the supplies that *net* gets its power from, directly or not."""
    found: Set[str] = set()
    waiting = [net]
    while waiting:
        rail = rails.get(waiting.pop())
        for source in (source for feed in rail.feeds for source in feed.sources) if rail else ():
            if source not in found:
                found.add(source)
                waiting.append(source)
    return found


def _add_other_feeds(circuit: Circuit, rails: Dict[str, Rail], paths: List[_Path]) -> None:
    """Follow the power from where it comes in through fuses, diodes and the like."""
    def spread() -> None:
        waiting = [net for net, rail in rails.items() if rail.feeds]
        while waiting:
            here = waiting.pop(0)
            for path in paths:
                if here not in (path.a, path.b) or path.one_way and here != path.a:
                    continue
                other = rails[path.b if here == path.a else path.a]
                if any(feed.part == path.part.reference for feed in (*rails[here].feeds, *other.feeds)):
                    continue
                # A diode back to the input of a regulator protects it and feeds nothing.
                if path.one_way and other.net in _upstream(rails, here) or other.feeds and not path.one_way:
                    continue
                fresh = not other.feeds
                certain = path.one_way or all(feed.certain for feed in rails[here].feeds)
                other.feeds.append(Feed(path.part.reference, path.part.value, path.kind, (here,),
                                       certain, f"from {here}"))
                voltage = rails[here].voltage
                if other.voltage is None and voltage and path.kind != "diode":
                    other.voltage = Voltage(voltage.volts, f"the same as {here}", False)
                if fresh:
                    waiting.append(other.net)

    def enter(wanted: Callable[[Part, Pin], Any], certain: bool, why: str) -> None:
        spread()
        for rail in rails.values():
            if not rail.feeds:
                parts = [circuit.part_of(pin) for pin in circuit.nets[rail.net] if wanted(circuit.part_of(pin), pin)]
                rail.feeds += [Feed(part.reference, part.value, kind_of(part), (), certain, why)
                               for part in {part.reference: part for part in parts if not part.dnp}.values()]

    enter(lambda part, _: kind_of(part) in ("battery", "source"), True, "a battery or source")
    enter(lambda part, pin: "bridge" in library_name(part).lower() and pin_name(pin) == "+",
          True, "the plus of a rectifier")
    enter(lambda part, _: kind_of(part) == "connector"
          and _INLET.search(f"{part.lib_id} {part.footprint} {part.value}"),
          False, "a connector that usually brings power in")
    enter(lambda part, _: kind_of(part) == "connector", False,
          "a connector, and no part on the board makes this supply")
    spread()
    for rail in rails.values():
        if not rail.feeds:
            rail.feeds += [Feed(link.part.reference, link.part.value, "resistor",
                                (link.net,), False, f"from {link.net}")
                           for link in resistors_on(circuit, rail.net) if link.net in rails and rails[link.net].feeds]
    enter(lambda part, _: kind_of(part) in ("other", "transformer"), False, "it is not clear what this part is")
    spread()


def _add_loads(circuit: Circuit, rail: Rail) -> None:
    feeding = {feed.part for feed in rail.feeds}
    for part in circuit.parts_on(rail.net):
        kind = kind_of(part)
        if part.reference in feeding:
            continue
        if kind == "connector":
            rail.connectors.append(part.reference)
        elif is_powered(part):
            pins = [pin for pin in supply_pins(part) if pin.net == rail.net]
            pins = pins or [pin for pin in part.pins if pin.net == rail.net
                            and any(_INPUT_PIN.fullmatch(name) for name in pin_names(pin))]
            if pins:
                rail.loads[part.reference] = [shown(pin) for pin in pins]
    for part in capacitors_on(circuit, rail.net):
        if is_reference(circuit, part.other_net(rail.net)):
            value = value_of(part)
            (rail.unread if value is None else rail.capacitors).append(part.reference)
            rail.capacitance += value or 0


def _fixed_output(part: Part) -> Optional[Voltage]:
    """Read the output voltage from a part number: ``AMS1117-3.3``, ``LM7805``, ``TLV1117LV33``."""
    for text in (part.value, part_number(part), library_name(part)):
        match = re.search(r"-(\d{1,2}[.V]\d{1,2})(?!\d)", text)
        volts = float(match[1].replace("V", ".")) if match else None
        if match := re.match(r"[A-Z]{0,3}78[LM]?(05|06|08|09|10|12|15|18|24)(?!\d)", text):
            volts = float(match[1])
        if match := re.search(r"1117(?:LV)?(18|25|33|50)(?!\d)", text):
            volts = float(match[1]) / 10
        if volts:
            return Voltage(volts, f"the part number {text}", False)
    return None


# --------------------------------------------------------------- pinouts


def pinout(part: Part, circuit: Circuit) -> List[Dict[str, str]]:
    """Return a row for each pin of *part*: its number, name, kind, net, and what is at the other end."""
    known = voltages(circuit)
    return [{
        "pin": pin.number, "name": re.sub(r"[~{}]|_(?=\{)", "", pin.name), "kind": pin.kind.replace("_", " "),
        "net": pin.net, "to": _other_end(circuit, part, pin, known),
    } for pin in part.pins]


_SHOWN = 4
_RANK = {"ic": 0, "connector": 1, "capacitor": 3}


def _other_end(circuit: Circuit, part: Part, pin: Pin, known: Dict[str, Voltage]) -> str:
    if not pin.net:
        return "not connected"
    if is_reference(circuit, pin.net):
        return "ground"
    if is_rail(circuit, pin.net):
        voltage = known.get(pin.net)
        return f"supply, {format_value(voltage.volts, 'V')}" if voltage else "supply"
    texts = []
    # Chips and connectors say more about a pin than its capacitors.
    for other in sorted(circuit.nets[pin.net], key=lambda other: _RANK.get(kind_of(circuit.part_of(other)), 2)):
        there = circuit.part_of(other)
        if there is part or kind_of(there) in ("testpoint", "mechanical"):
            continue
        beyond = there.other_net(pin.net)
        if beyond and len(there.pins) <= 4 and kind_of(there) not in ("ic", "connector"):
            text = " ".join(filter(None, (there.reference, there.value, "to", _short(beyond))))
        else:
            text = shown(other)
        texts.append(f"{text}, not placed" if there.dnp else text)
    texts = list(dict.fromkeys(texts))
    if not texts:
        return "nothing else"
    more = len(texts) - _SHOWN
    return "; ".join(texts[:_SHOWN]) + (f"; and {more} more" if more > 0 else "")


def _short(net: str) -> str:
    return net.rsplit("/", 1)[-1] if net.startswith("/") else net
