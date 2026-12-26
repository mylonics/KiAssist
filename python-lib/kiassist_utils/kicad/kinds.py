"""What a part is and what a net carries, as far as the schematic says.

Libraries differ: the same resistor is ``Device:R`` with the value ``10k``, or
``R_10k_0402``, or ``R0402_10K_1%``.  What cannot be told is ``"other"`` or
``None``, so that a check can leave it alone instead of guessing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Dict, Iterable, List, Optional, Set, Tuple

from .circuit import Circuit, Part, Pin
from .values import is_ground, parse_value, rail_voltage, rated_voltage

# ----------------------------------------------------------------- parts

#: By the name in the library or the footprint, which says more than the reference.
_NAMES: Tuple[Tuple[str, str], ...] = (
    ("source", r"^Simulation_SPICE:[VI]|^SPICE_Basic:V|:V(DC|SIN|PULSE|PWL|SOURCE)\b|:[VI]\w+-Simulation_SPICE"),
    ("mechanical", r":(MountingHole|Fiducial|Logo|Mech_|Graphic|MOUNTING_HOLE)|^Mechanical:"),
    ("testpoint", r":Test_?Point|:TP_|^TestPoint:"),
    ("jumper", r"^Jumper:|:(Solder)?Jumper|:NetTie|:Net-Tie"),
    ("battery", r":Battery"),
    ("connector", r"^Connector|:Conn_|:CONN_\d|:USB_[ABC]|:USB-C"
                  r"|:Screw_Terminal|:Barrel_Jack|:Bus_|:DB\d+|:JACK|:DC-?0"),
    ("switch", r"^Switch:|:SW_"),
    ("crystal", r":(Crystal|XTAL)(?!\w*Osc)"),
    ("oscillator", r"^Oscillator:|:Oscillator"),
    ("resonator", r":Resonator"),
    ("ferrite", r":(FerriteBead|Ferrite)"),
    ("fuse", r":(Poly)?Fuse"),
    ("thermistor", r":Thermistor|:Varistor|:NTC"),
    ("transformer", r":Transformer"),
)
_BY_NAME = [(kind, re.compile(pattern, re.IGNORECASE)) for kind, pattern in _NAMES]
_BY_FOOTPRINT = re.compile(r"^Connector|:(Pin(Header|Socket)|JST_|TerminalBlock|CONN|"
                           r"USB[_-]|Tag-Connect|HDR)", re.IGNORECASE)
_BY_PREFIX: Dict[str, str] = {
    **dict.fromkeys(("C", "CP", "CV"), "capacitor"), "L": "inductor", "FB": "ferrite", "F": "fuse", "Y": "crystal",
    **dict.fromkeys(("D", "CR", "ZD", "VD", "DZ", "TVS"), "diode"), **dict.fromkeys(("LED", "LD"), "diode"),
    **dict.fromkeys(("Q", "M", "T"), "transistor"), **dict.fromkeys(("U", "IC"), "ic"),
    **dict.fromkeys(("J", "P", "CN", "CON", "CONN", "USB", "XS", "TB", "JFP", "BUS"), "connector"),
    **dict.fromkeys(("SW", "S", "BTN", "PB", "K"), "switch"), **dict.fromkeys(("JP", "SJ", "NT", "W"), "jumper"),
    **dict.fromkeys(("TP",), "testpoint"), **dict.fromkeys(("H", "MH", "FID", "MK", "LOGO", "MT"), "mechanical"),
    **dict.fromkeys(("BT", "BAT"), "battery"), **dict.fromkeys(("OSC",), "oscillator"),
    **dict.fromkeys(("RV", "POT", "VR"), "potentiometer"), **dict.fromkeys(("RT", "TH", "NTC"), "thermistor"),
}
_LED = re.compile(r"(?<![A-Za-z])LED(?![A-Za-z]*\s*driver)|light emitting", re.IGNORECASE)


def library_name(part: Part) -> str:
    """``R_Small`` for ``Device:R_Small``."""
    return part.lib_id.rpartition(":")[2]


def described(part: Part) -> str:
    """Return the texts that say what *part* is, to search in."""
    more = part.field_named("Part Description", "Description")
    return " ".join((part.value, library_name(part), part.description, part.keywords, part_number(part), more))


def part_number(part: Part) -> str:
    """Return the manufacturer's part number, if a field has it."""
    return part.field_named(
        "MPN", "Manufacturer Part Number", "Manufacturer_Part_Number", "Mfr Part Number", "Mfr. Part #", "Mfr Part",
        "MFPN", "PartNumber", "P/N",
    ).strip()


@lru_cache(maxsize=4096)
def _by_library(lib_id: str, footprint: str) -> str:
    kind = next((kind for kind, pattern in _BY_NAME if pattern.search(lib_id)), "")
    return kind or ("connector" if _BY_FOOTPRINT.search(footprint) else "")


def kind_of(part: Part) -> str:
    """Return what *part* is, in one word: ``"resistor"``, ``"led"``, ``"ic"`` ... or ``"other"``."""
    if kind := _by_library(part.lib_id, part.footprint):
        return kind
    prefix = part.prefix.upper()
    kind = _BY_PREFIX.get(prefix, "")
    if (kind == "diode" or not kind) and _LED.search(f"{library_name(part)} {part.description} {part.value} {prefix}"):
        if led_poles(part):
            return "led"
    # RSENSE1, RCAN201: the reference says what the resistor is for.
    if not kind and prefix.startswith("R") and (len(part.pins) == 2 or prefix in ("R", "RN", "RR", "RA", "RP")):
        return "resistor"
    if kind == "transistor" and len(part.pins) < 3:
        return "other"
    if kind == "potentiometer" and len(part.pins) != 3:
        return "ic"  # VR is a potentiometer or a voltage regulator
    if prefix == "X" and len(part.pins) in (2, 4) and not any(pin.kind in ("power_in", "output") for pin in part.pins):
        return "crystal"
    if prefix in ("X", "Y") and any(pin.kind == "output" for pin in part.pins):
        return "oscillator"
    return kind or "other"


def is_powered(part: Part) -> bool:
    """Say if *part* takes or makes supplies as an IC does: also oscillators and unknown parts with supply pins."""
    kind = kind_of(part)
    if kind == "other":
        return any(pin.kind in ("power_in", "power_out") for pin in part.pins)
    return kind in ("ic", "oscillator")


def protects(part: Part) -> bool:
    """Say if a part only guards against ESD, and draws nothing."""
    return bool(re.search(r"\bTVS|ESD|TPD\d|PRTR|USBLC|RCLAMP|IP4\d{3}|SRV05", described(part), re.IGNORECASE))


def may_leave_board(kind: str) -> bool:
    """Say if a net on such a part may go on where the schematic does not show it."""
    return kind in ("connector", "other", "battery", "source")


_WORD = re.compile(r"[\s_/]+")


def value_of(part: Part) -> Optional[float]:
    """Return the value of a passive part, also from ``C_22u_16V_0603`` or ``R0402_10K_1%``."""
    found = read_value(part.value)
    if found is None and part.fields:
        texts = (part.field_named(name) for name in ("Val", "Resistance", "Capacitance"))
        found = next((value for text in texts if (value := read_value(text)) is not None), None)
    return found


@lru_cache(maxsize=4096)
def read_value(text: str) -> Optional[float]:
    """Return the value in *text*, which may have other words around it."""
    found = parse_value(_usual(text))
    if found is not None:
        return found
    # A bare number is a package, 0402.
    words = [word for word in _WORD.split(text)
             if re.match(r"\d", word) and not re.fullmatch(r"[\d.]+", word) and not re.search(r"[VW%]", word)]
    return next((value for word in words if (value := parse_value(_usual(word))) is not None), None)


def rating_of(part: Part) -> Tuple[Optional[float], str]:
    """Return the voltage a capacitor is made for, and where that is written."""
    for text, place in ((part.value, "value"),
                        (part.field_named("Voltage", "Voltage Rating", "Rated Voltage", "VRated"), "field"),
                        (part.field_named("Part Description", "Characteristics"), "description"),
                        (part.description, "description")):
        text = text.strip()
        volts = rated_voltage(text) or (parse_value(text) if place == "field" and text[:1].isdigit() else None)
        if volts is None and place == "value":
            volts = next((found for word in re.split(r"[_/\s]+", text) if (found := rated_voltage(word))), None)
        if volts:
            return volts, place
    return None, ""


def _usual(text: str) -> str:
    """``10UF`` is ``10uF``, ``10Meg`` is ``10M`` and ``8x10K`` a network of ``10K``."""
    text = re.sub(r"^\s*\d+\s*[xX]\s*(?=\d)", "", text)
    text = re.sub(r"(?<=\d)\s*Meg", "M", text)
    return re.sub(r"(?<=[\d.])([UNP])(?=F\b)", lambda match: match[1].lower(), text)


# ------------------------------------------------------------------ pins


def pin_name(pin: Pin) -> str:
    """Return the name without KiCad's markup, in capitals: ``VIN`` for ``V_{IN}``."""
    return re.sub(r"[~{}]|_(?=\{)", "", pin.name).upper()


def pin_names(pin: Pin) -> List[str]:
    """Return each function of a pin: ``GPIO3`` and ``SDA`` for ``GPIO3/SDA``."""
    return [name for name in re.split(r"[/\s()]+", pin_name(pin)) if name]


def shown(pin: Pin) -> str:
    """``U1.7 (SDA)``"""
    name = re.sub(r"[~{}]|_(?=\{)", "", pin.name)
    return f"{pin.id} ({name})" if name and name != pin.number else pin.id


def listed(names: Iterable[str], limit: int = 12) -> str:
    """``R1, R2 and R3``, cut off when there are many."""
    names = list(dict.fromkeys(names))
    if len(names) > limit:
        return f"{', '.join(names[:limit])} and {len(names) - limit} more"
    return " and ".join(filter(None, (", ".join(names[:-1]), names[-1]))) if names else ""


def _one_net(pins: Iterable[Pin]) -> Optional[Pin]:
    pins = list(pins)
    return pins[0] if pins and len({pin.net for pin in pins}) == 1 else None


def poles(part: Part) -> Optional[Tuple[Pin, Pin]]:
    """Return the plus and minus pin of a polarised part with two sides, or ``None``.

    For a diode that is the anode and the cathode.
    """
    plus = _one_net(pin for pin in part.pins if pin_name(pin) in ("A", "ANODE", "+"))
    minus = _one_net(pin for pin in part.pins if pin_name(pin) in ("K", "C", "CATHODE", "KATHODE", "-"))
    if plus and minus and len({pin.net for pin in part.pins}) <= 2:
        return plus, minus
    if re.match(r"Device:C_Polarized|Device:CP", part.lib_id) and len(part.pins) == 2:
        return part.pins[0], part.pins[1]  # KiCad's own symbols have the plus on pin 1
    return None


def led_poles(part: Part) -> List[Tuple[Pin, Pin]]:
    """Return anode and cathode of each LED in a part, which may hold several colours."""
    anodes = [pin for pin in part.pins if re.fullmatch(r"[RGBWY]?A\d?|ANODE", pin_name(pin))]
    cathodes = [pin for pin in part.pins if re.fullmatch(r"[RGBWY]?[KC]\d?|CATHODE", pin_name(pin))]
    if len(anodes) == 1:
        return [(anodes[0], cathode) for cathode in cathodes]
    if len(cathodes) == 1:
        return [(anode, cathodes[0]) for anode in anodes]
    by_colour = {pin_name(pin)[:-1]: pin for pin in cathodes}
    pairs = [(pin, by_colour[pin_name(pin)[:-1]]) for pin in anodes if pin_name(pin)[:-1] in by_colour]
    return pairs if len(pairs) == len(anodes) == len(cathodes) else []


@dataclass(frozen=True)
class Fet:
    """One MOSFET, of the one or two in a part."""

    part: Part
    gate: Pin
    source: Pin
    drain: Pin


def fets(part: Part) -> List[Fet]:
    """Return the MOSFETs in *part*, by the names of its pins."""
    pins: Dict[Tuple[str, str], List[Pin]] = {}
    for pin in part.pins:
        match = re.fullmatch(r"([GSD])([12]?)|([12])([GSD])", pin_name(pin))
        if match:
            pins.setdefault((match[2] or match[3] or "", match[1] or match[4]), []).append(pin)
    ends = ([_one_net(pins.get((unit, name), ())) for name in "GSD"]
            for unit in dict.fromkeys(unit for unit, _ in pins))
    return [Fet(part, gate, source, drain) for gate, source, drain in ends if gate and source and drain]


@dataclass(frozen=True)
class Amplifier:
    """One operational amplifier, of the one to four in a part."""

    part: Part
    output: Pin
    plus: Pin
    minus: Pin


_OP_AMP = re.compile(r"Amplifier_Operational:|\bop-?\s?amps?\b|operational amp", re.IGNORECASE)
_AMPLIFIER_PIN = re.compile(r"([A-D1-4]?)(?:IN)?([+-])(?:IN)?([A-D1-4]?)|([A-D1-4]?)OUT([A-D1-4]?)|")


def amplifiers(part: Part) -> List[Amplifier]:
    """Return the operational amplifiers in *part*, whether each has a unit of its own or all are in one box."""
    if kind_of(part) != "ic" or not _OP_AMP.search(f"{part.lib_id} {described(part)}"):
        return []
    found: Dict[Tuple[int, str], Dict[str, List[Pin]]] = {}
    for pin in part.pins:
        match = _AMPLIFIER_PIN.fullmatch(pin_name(pin))
        # An output often has no name.
        if match and (match[2] or pin.kind == "output"):
            letter = next(filter(None, (match[1], match[3], match[4], match[5])), "")
            found.setdefault((pin.unit, letter), {}).setdefault(match[2] or "out", []).append(pin)
    return [
        Amplifier(part, pins["out"][0], pins["+"][0], pins["-"][0]) for pins in found.values()
        if sorted(pins) == ["+", "-", "out"] and all(len(some) == 1 for some in pins.values())
    ]


# ------------------------------------------------------------------ nets

#: Words that make a net a signal, or the inside of a regulator, whatever voltage it names.
_SIGNALS = re.compile(
    r"EN\d?|ENABLE|PG|PGOOD|PWRGD|GOOD|OK|SW\d?|LX\d?|PH|PHASE|BOOT|BST|FB|SENSE|SNS|ADJ|MODE\d?|ISET|ILIM|VSET|"
    r"SDA|SCL|SCK|MISO|MOSI|CLK|TXD?\d?|RXD?\d?|INT|IRQ|N?RST|RESET|DET|ALERT|FAULT|FLT|FLG|PWM|TACH|"
    r"IO\d*|GPIO\w*|LED\w*|CTRL|SEL|STAT|MON|DIV|PEN|SYNC|VSYNC|ID|PULLUP|5VPG|\d+V\d*PG"
)
#: Words that may stand next to the voltage in a label that is still a supply.
_SUPPLIES = re.compile(
    r"OUT\d?|IN|SYS|USB|LDO|AUX|STBY|MAIN|BATT?|VBUS|EXT|A|D|ANA|DIG|RF|AON|REG|M2|FMC|SUPPLY|PWR|POWER")
_LETTER_SIGN = re.compile(r"([PMN])(\d+)V(\d*)(?:_[A-Z0-9_]+)?")


def _last(net: str) -> str:
    return net.rsplit("/", 1)[-1]


def _words(net: str) -> List[str]:
    return [word for word in re.split(r"[^A-Z0-9.,+]+", re.sub(r"[~{}]", "", _last(net)).upper()) if word]


@lru_cache(maxsize=16384)
def named_voltage(net: str) -> Optional[float]:
    """Return the voltage of a supply by its name, or ``None``.

    Unlike ``rail_voltage`` this leaves out signals with the voltage they swing
    to in their name, ``I2C_SDA_1V8`` or ``5V_EN``, and reads ``P3V3``.
    """
    name, words = _last(net), _words(net)
    if not net or net.startswith("Net-(") or any(_SIGNALS.fullmatch(word) for word in words):
        return None
    if match := _LETTER_SIGN.fullmatch(name.upper()):
        volts = float(f"{match[2]}.{match[3] or 0}")
        return volts if match[1] == "P" else -volts
    volts = rail_voltage(net)
    if volts is None or volts == 0:
        return None
    if net.startswith("/") and name[0] not in "+-":
        # A plain label: only when every other word belongs to a supply.
        at = next((n for n, word in enumerate(words) if re.search(r"\dV", word)), len(words))
        before, after = words[:at], words[at + 1:]
        if not all(_SUPPLIES.fullmatch(word) or re.fullmatch(r"V(CC|DD|IN|OUT|SYS|BAT)", word) for word in before):
            return None
        if not all(_SUPPLIES.fullmatch(word) for word in after):
            return None
    return volts


def is_reference(circuit: Circuit, net: str) -> bool:
    """Say if *net* is a ground.

    ``VSS`` and ``VEE`` are one only in a design without a net called GND;
    otherwise they may be the negative supply.
    """
    if re.fullmatch(r"V[SE][SE]A?", _last(net), re.IGNORECASE):
        return not any("GND" in _last(other).upper() for other in circuit.nets)
    return is_ground(net) or net == "0" or bool(re.search(r"(?:^|_)[A-Z]?GND[A-Z]*\d?$", _last(net), re.IGNORECASE))


def is_rail(circuit: Circuit, net: str) -> bool:
    """Say if *net* is a supply that is not a ground, and not a signal named after one."""
    if not net or is_reference(circuit, net):
        return False
    if named_voltage(net) is not None:
        return True
    # Without a voltage in the name it has a power symbol.
    return circuit.is_supply(net) and rail_voltage(net) is None


_POSITIVE = re.compile(r"\+.*|V(CC|DD|BUS|IN|BAT|SYS|OUT|M|PP)\w*|P\d+V\d*.*|VDC", re.IGNORECASE)


def polarity(circuit: Circuit, net: str) -> Optional[int]:
    """Return 1 for a positive supply, 0 for a ground, -1 for a negative one, ``None`` for the rest."""
    if is_reference(circuit, net):
        return 0
    volts = named_voltage(net)
    if volts is not None:
        return 1 if volts > 0 else -1
    if is_rail(circuit, net):
        return -1 if _last(net).startswith("-") else 1 if _POSITIVE.fullmatch(_last(net)) else None
    return None


# ------------------------------------------------------- what is on a net


@dataclass(frozen=True)
class Link:
    """A resistor from a net to another one."""

    part: Part
    ohms: Optional[float]
    net: str  #: the net on the other side; empty when the schematic does not say

    def __str__(self) -> str:
        return f"{self.part.reference} ({self.part.value}) to {self.net or 'an unknown net'}"


def resistors_on(circuit: Circuit, net: str) -> List[Link]:
    """Return the resistors on *net*, also those in a network."""
    found = []
    for part in circuit.parts_on(net):
        if kind_of(part) != "resistor":
            continue
        ohms = value_of(part)
        if len(part.nets()) <= 2 and len(part.pins) <= 4:
            if other := part.other_net(net):
                found.append(Link(part, ohms, other))
            continue
        for pin in part.pins:
            if pin.net == net:
                found += [Link(part, ohms, other) for other in _across(part, pin)]
    return found


def _across(part: Part, pin: Pin) -> List[str]:
    """Return the nets behind *pin* in a resistor network."""
    common = [p for p in part.pins if pin_name(p) in ("COM", "COMMON", "CC")]
    if common:
        return [p.net for p in part.pins if p.net and p not in common] if pin in common else [common[0].net]
    # R1.1 and R1.2 are the ends of one resistor.
    match = re.fullmatch(r"(R\d+)\.([12])", pin_name(pin))
    if match:
        other = part.pin(f"{match[1]}.{'2' if match[2] == '1' else '1'}")
        return [other.net] if other and other.net else []
    return [""]


def in_series(circuit: Circuit, link: Link, start: str) -> Link:
    """Return *link* with the resistors in series behind it added."""
    seen = {start}
    while link.net and link.net not in seen:
        seen.add(link.net)
        pins = [pin for pin in circuit.nets[link.net] if not circuit.part_of(pin).dnp]
        onward = [more for more in resistors_on(circuit, link.net) if more.part is not link.part]
        # Nothing may branch off between the two, except a test point.
        others = [pin for pin in pins if kind_of(circuit.part_of(pin)) != "testpoint"]
        if len(others) != 2 or len(onward) != 1 or is_rail(circuit, link.net):
            break
        ohms = None if link.ohms is None or onward[0].ohms is None else link.ohms + onward[0].ohms
        link = Link(link.part, ohms, onward[0].net)
    return link


def parallel(links: Iterable[Link]) -> Optional[float]:
    """Return the ohms of *links* side by side, or ``None`` when one of them is not known."""
    ohms = [link.ohms for link in links]
    if not ohms or any(value is None or value <= 0 for value in ohms):
        return None
    return 1 / sum(1 / value for value in ohms if value)


def capacitors_on(circuit: Circuit, net: str) -> List[Part]:
    """Return the placed capacitors with one side on *net* and the other elsewhere."""
    return [part for part in circuit.parts_on(net) if kind_of(part) == "capacitor" and part.other_net(net)]


def passes(part: Part, limit: float) -> bool:
    """Say if a part joins its two nets for direct current, with at most *limit* ohms."""
    kind = kind_of(part)
    if kind == "resistor":
        ohms = value_of(part)
        return ohms is not None and ohms <= limit
    if kind == "jumper":
        return not re.search(r"open", library_name(part), re.IGNORECASE) or "bridged" in library_name(part).lower()
    return kind in ("ferrite", "fuse", "inductor")


def joined(circuit: Circuit, net: str, limit: float = 1.0) -> List[str]:
    """Return *net* and the nets that series parts of up to *limit* ohms join to it.

    A supply is an end: what is behind it is another circuit.
    """
    found, waiting = [net], [net]
    while waiting:
        here = waiting.pop()
        if here != net and (is_rail(circuit, here) or is_reference(circuit, here)):
            continue
        for part in circuit.parts_on(here):
            other = part.other_net(here)
            if other and other not in found and len(part.pins) <= 4 and passes(part, limit):
                found.append(other)
                waiting.append(other)
    return found


def rail_behind(circuit: Circuit, net: str) -> str:
    """Return the supply that *net* is, or gets from a jumper, ferrite or 0 ohm resistor, or ``""``."""
    return next((other for other in joined(circuit, net) if is_rail(circuit, other)), "")


def supply_pins(part: Part) -> List[Pin]:
    """Return the pins that power *part*, without its grounds."""
    pins = [pin for pin in part.pins if pin.net and not _is_ground_pin(pin)]
    powered = [pin for pin in pins if pin.kind == "power_in"]
    if powered:
        return powered
    # Converted libraries do not say what kind their pins are.
    return [pin for pin in pins if re.fullmatch(r"[ADP]?V(CC|DD|IN|BAT)[A-Z]?\d*|VS|V\+|VBUS|3V3|IN\d?", pin_name(pin))]


def _is_ground_pin(pin: Pin) -> bool:
    return is_ground(pin.net) or bool(re.search(r"GND|^V-$|^V[SE][SE]|^E?PA?D$|^EP$", pin_name(pin)))


def devices(circuit: Circuit, nets: Iterable[str]) -> List[Part]:
    """Return the ICs on *nets*, each once."""
    found: Dict[str, Part] = {}
    for net in nets:
        found.update((part.reference, part) for part in circuit.parts_on(net) if kind_of(part) == "ic")
    return list(found.values())


def leaves_board(circuit: Circuit, nets: Iterable[str]) -> List[Part]:
    """Return the connectors on *nets*, and parts that may be one."""
    found: Dict[str, Part] = {}
    for net in nets:
        found.update((part.reference, part) for part in circuit.parts_on(net) if may_leave_board(kind_of(part)))
    return list(found.values())


def pins_of(circuit: Circuit, net: str, kinds: Set[str]) -> List[Pin]:
    """Return the pins on *net* that belong to placed parts of *kinds*."""
    return [pin for pin in circuit.nets.get(net, [])
            if not circuit.part_of(pin).dnp and kind_of(circuit.part_of(pin)) in kinds]


# ------------------------------------------------------------ chip sizes

_METRIC = {
    "0603": "0201", "1005": "0402", "1608": "0603", "2012": "0805", "3216": "1206", "3225": "1210", "4532": "1812",
    "5025": "2010", "6332": "2512",
}
CHIP_SIZES = ("01005", "0201", "0402", "0603", "0805", "1206", "1210", "1812", "2010", "2512")


def chip_size(part: Part) -> str:
    """Return the size of a two-ended chip in inches, ``"0402"``, or ``""`` for any other package."""
    name = part.footprint.rpartition(":")[2]
    # IPC names count in millimetres: CAPC1005X70N is an 0402.
    if match := re.match(r"(?:RES|CAP|IND|LED|DIO|FUS|BEAD)[A-Z]*?C?(\d{4})X", name):
        return _METRIC.get(match[1], "")
    if match := re.search(rf"(?<!\d)({'|'.join(CHIP_SIZES)})(?!\d)", name):
        return match[1]
    if match := re.search(r"(?<!\d)(\d{4})(?!\d)", name):
        return _METRIC.get(match[1], "")
    return ""
