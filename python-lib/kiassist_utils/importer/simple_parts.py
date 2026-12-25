"""Resistors, capacitors, inductors and diodes, drawn with what KiCad has.

Nobody needs a new drawing for a resistor: KiCad has the symbol, the footprint
of every common size and its 3D model.  Only the values are new, and the name
that says them: ``R_4.7k_0603_0.1W_1%``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional

from ..kicad.values import format_value, parse_value

#: The symbol of each kind, unless the user chose another one.
SYMBOLS = {
    "resistor": "Device:R_Small_US", "capacitor": "Device:C_Small", "inductor": "Device:L_Small", "diode": "Device:D_Small",
}
#: A diode with another curve has a symbol of its own.
_DIODE_SYMBOLS = {"Schottky": "Device:D_Schottky_Small", "Zener": "Device:D_Zener_Small"}
_PREFIXES = {"resistor": "R", "capacitor": "C", "inductor": "L", "diode": "D"}
_UNITS = {"resistor": "", "capacitor": "F", "inductor": "H"}

_METRIC = {
    "01005": "0402", "0201": "0603", "0402": "1005", "0603": "1608", "0805": "2012", "1206": "3216", "1210": "3225",
    "1812": "4532", "2010": "5025", "2512": "6332",
}
_CHIPS = {"resistor": "Resistor_SMD:R", "capacitor": "Capacitor_SMD:C", "inductor": "Inductor_SMD:L"}
_DIODE_FOOTPRINTS = {
    "SOD-123F": "D_SOD-123F", "SOD-123": "D_SOD-123", "SOD-323": "D_SOD-323", "SOD-523": "D_SOD-523",
    "DO-214AC": "D_SMA", "SMA": "D_SMA", "DO-214AA": "D_SMB", "SMB": "D_SMB", "DO-214AB": "D_SMC", "SMC": "D_SMC",
    "LL-34": "D_MiniMELF", "SOD-80": "D_MiniMELF",
}
#: The sizes to choose from when none was named.
_USUAL_SIZES = ("0402", "0603", "0805")

#: JLCPCB's categories with parts that have two pins and look like KiCad's.
_CATEGORIES = (
    (re.compile(r"chip resistor|current sense resistor|shunt resistor", re.IGNORECASE), "resistor", ""),
    (re.compile(r"multilayer ceramic capacitor", re.IGNORECASE), "capacitor", ""),
    (re.compile(r"inductors", re.IGNORECASE), "inductor", ""),
    (re.compile(r"schottky", re.IGNORECASE), "diode", "Schottky"),
    (re.compile(r"zener", re.IGNORECASE), "diode", "Zener"),
    (re.compile(r"switching diode|diodes - general purpose|fast recovery", re.IGNORECASE), "diode", ""),
)
#: What JLCPCB calls the values, and what they are called on the symbol.
_SPECS = {
    "Tolerance": ("Tolerance",), "Power": ("Power(Watts)",),
    "Voltage": ("Voltage Rating", "Voltage - DC Reverse(Vr)", "Zener Voltage(Nom)"),
    "Current": ("Current Rating", "Current - Rectified"), "Dielectric": ("Temperature Coefficient",),
}
_VALUES = {"resistor": "Resistance", "capacitor": "Capacitance", "inductor": "Inductance"}
#: What the name of each kind says, after its value and size.
_IN_NAME = {
    "resistor": ("Power", "Tolerance"), "capacitor": ("Voltage", "Dielectric"), "inductor": ("Current", "Tolerance"),
    "diode": ("Voltage", "Current"),
}


@dataclass(frozen=True)
class SimplePart:
    """A part that is described by a few values."""

    kind: str
    #: As it stands on the sheet: ``4.7k``.  A diode has its number there.
    value: str
    package: str
    #: Tolerance, power and so on, by the name of the field.
    specs: Dict[str, str] = field(default_factory=dict)
    type: str = ""

    @property
    def prefix(self) -> str:
        return _PREFIXES[self.kind]

    @property
    def name(self) -> str:
        words = [self.prefix, self.type, self.value, self.package, *(self.specs.get(key, "") for key in _IN_NAME[self.kind])]
        return "_".join(re.sub(r"\s+", "", word) for word in words if word)

    @property
    def footprint(self) -> str:
        """The footprint that KiCad has for it, as ``library:name``, or ``""``."""
        return _footprint(self.kind, self.package)

    def symbol(self, chosen: Mapping[str, str]) -> str:
        """Return the symbol to draw it with, as ``library:name``."""
        usual = SYMBOLS[self.kind]
        wanted = chosen.get(self.kind) or usual
        return _DIODE_SYMBOLS.get(self.type, usual) if wanted == usual else wanted

    @property
    def text(self) -> str:
        """The values in one line."""
        return ", ".join(filter(None, [self.value, *self.specs.values(), self.package]))


def _footprint(kind: str, package: str) -> str:
    if kind == "diode":
        for name, footprint in _DIODE_FOOTPRINTS.items():
            if re.search(rf"(?<![A-Z0-9]){re.escape(name)}(?![A-Z0-9])", package.upper()):
                return f"Diode_SMD:{footprint}"
        return ""
    metric = _METRIC.get(package)
    return f"{_CHIPS[kind]}_{package}_{metric}Metric" if metric else ""


def _value(kind: str, text: str) -> str:
    """Return a value the short way: ``4.7k`` for ``4.7kΩ`` or ``4K7``."""
    number = parse_value(re.sub(r"(?<=\d)K", "k", text.replace("Ω", "Ω")))
    if number is None:
        return ""
    return format_value(number, _UNITS[kind], digits=4).replace("µ", "u")


def from_catalogue(row: Mapping[str, Any]) -> Optional[SimplePart]:
    """Return the simple part that a row of :func:`~.part_lookup.jlcpcb_parts` describes, or ``None``."""
    category, specs = row.get("category") or "", row.get("specs") or {}
    kind, sort = next(((kind, sort) for pattern, kind, sort in _CATEGORIES if pattern.search(category)), ("", ""))
    package = str(row.get("package") or "").strip()
    if not kind or not _footprint(kind, package):
        return None
    if kind == "diode" and not re.search(r"standalone|independent", specs.get("Diode Configuration", ""), re.IGNORECASE):
        return None  # two in one package
    value = row.get("mpn", "") if kind == "diode" else _value(kind, specs.get(_VALUES[kind], ""))
    if not value:
        return None
    said = {}
    for name, keys in _SPECS.items():
        text = next((specs[key] for key in keys if specs.get(key)), "").lstrip("±").strip()
        # A resistor has a temperature coefficient too, in ppm.
        if text and text != "-" and (name != "Dielectric" or kind == "capacitor"):
            said[name] = text
    if watts := parse_value(said.get("Power", "")):
        said["Power"] = f"{watts:g}W"
    if kind == "diode":
        package = _footprint(kind, package).partition(":D_")[2]
    return SimplePart(kind, value, package, said, sort)


_WORDS = (
    ("resistor", re.compile(r"\b(?:chip )?(?:resistors?|res)\b", re.IGNORECASE)),
    ("capacitor", re.compile(r"\b(?:ceramic |mlcc )?(?:capacitors?|caps?|mlcc)\b", re.IGNORECASE)),
    ("inductor", re.compile(r"\b(?:inductors?|coils?)\b", re.IGNORECASE)),
)
_NUMBER = r"\d+(?:\.\d+)?"
_WANTED = {
    "capacitor": re.compile(rf"(?<![\w.])(?:{_NUMBER}\s?[pnuµμm]F|\d+[pnuµμ]\d+F?)(?!\w)", re.IGNORECASE),
    "inductor": re.compile(rf"(?<![\w.])(?:{_NUMBER}\s?[pnuµμm]H|\d+[nuµμ]\d+H)(?!\w)", re.IGNORECASE),
    "resistor": re.compile(rf"(?<![\w.])(?:{_NUMBER}\s?(?:[mkKMR]?\s?(?:Ω|Ω|[Oo]hms?)|[kKMR])|\d+[kKMRr]\d+)(?!\w)"),
}
_MORE = {
    "Tolerance": re.compile(rf"±?({_NUMBER}\s?%)"), "Voltage": re.compile(rf"(?<![\w.])({_NUMBER}\s?V)(?!\w)"),
    "Power": re.compile(rf"(?<![\w.])({_NUMBER}\s?m?W|1/\d+\s?W)(?!\w)"),
    "Current": re.compile(rf"(?<![\w.])({_NUMBER}\s?m?A)(?!\w)"),
    "Dielectric": re.compile(r"\b(X[5678][RST]|C0G|NP0|Y5V)\b", re.IGNORECASE),
}


def from_words(text: str) -> List[SimplePart]:
    """Return the parts that ``"resistor 4.7k 0603 1%"`` can mean: one, or one of each usual size.

    Nothing when a word says more than these values do.
    """
    rest, kinds = f" {text.strip()} ", []
    for kind, pattern in _WORDS:
        rest, found = pattern.subn(" ", rest)
        kinds += [kind] if found else []
    size = re.search(rf"(?<!\S)({'|'.join(_METRIC)})(?!\S)", rest)
    if size:
        rest = rest.replace(size[0], " ", 1)
    values = {}
    for kind, pattern in _WANTED.items():
        if match := pattern.search(rest):
            values[kind] = match[0]
            rest = rest.replace(match[0], " ", 1)
    if not values and kinds == ["resistor"] and (match := re.search(rf"(?<!\S){_NUMBER}(?!\S)", rest)):
        values["resistor"], rest = match[0], rest.replace(match[0], " ", 1)
    specs = {}
    for name, pattern in _MORE.items():
        if match := pattern.search(rest):
            specs[name], rest = re.sub(r"\s", "", match[1]), rest.replace(match[0], " ", 1)
    if len(values) != 1 or re.sub(r"\b(?:smd|smt|chip|for|a|an)\b|[\s,;]", "", rest, flags=re.IGNORECASE):
        return []
    kind, value = next(iter(values.items()))
    value = _value(kind, value)
    if not value or kinds and kinds != [kind]:
        return []
    return [SimplePart(kind, value, package, specs) for package in ([size[1]] if size else _USUAL_SIZES)]
