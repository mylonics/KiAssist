"""Component values and ratings, read from the texts people write.

``4k7``, ``4.7 kOhm`` and ``4700`` are the same resistor.  KiCad keeps values
as text, so everything that calculates with them starts here.
"""

from __future__ import annotations

import re
from typing import Optional

_PREFIXES = {
    "f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3,
    "": 1.0, "r": 1.0, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9,
}
_NUMBER = r"\d+(?:[.,]\d+)?|[.,]\d+"
_UNITS = r"[Oo]hms?|OHMS?|Ω|Ω|[Hh][Zz]|farads?|F|henrys?|H|V|A|W|R|s"

#: 4k7, 2R2, 4u7F: the prefix stands where the decimal point would be.
_INFIX = re.compile(rf"(\d+)([fpnuµμmrRkKMG])(\d+)(?:\s*(?:{_UNITS}))?")
_PLAIN = re.compile(rf"({_NUMBER})(?:\s*([fpnuµμmkKMG]))?(?:\s*({_UNITS}))?")

_VOLTS = re.compile(rf"(?<![\w.,])({_NUMBER})\s*(k|m)?V(?:DC|dc|ac|AC)?(?![\w])")
_VOLTS_INFIX = re.compile(r"(?<![\w.,])(\d+)V(\d+)(?!\w)")
_PERCENT = re.compile(rf"({_NUMBER})\s*%")


def _number(text: str) -> float:
    return float(text.replace(",", "."))


def parse_value(text: str) -> Optional[float]:
    """Return the value at the start of *text* in base units, or ``None``.

    ``"4k7"`` is 4700, ``"100nF 16V X7R"`` is 1e-7, ``"10M"`` is ten million
    and ``"10m"`` a hundredth.  ``"LM358"`` and ``"DNP"`` have no value.
    """
    text = text.strip()
    # The value is the first word, or the first two in "4.7 kOhm".
    match = _INFIX.match(text)
    if match and _ends(text, match.end()):
        prefix = match[2] if match[2] != "R" else "r"
        return _number(f"{match[1]}.{match[3]}") * _PREFIXES[prefix]
    match = _PLAIN.match(text)
    if match and _ends(text, match.end()):
        return _number(match[1]) * _PREFIXES[match[2] or ""]
    return None


def _ends(text: str, position: int) -> bool:
    return position == len(text) or text[position] in " \t/,;_±("


def format_value(value: float, unit: str = "", digits: int = 3) -> str:
    """Return *value* with the usual prefix: ``4700`` is ``4.7k``."""
    if value == 0:
        return f"0{unit}"
    for prefix, factor in (("G", 1e9), ("M", 1e6), ("k", 1e3), ("", 1.0), ("m", 1e-3), ("µ", 1e-6), ("n", 1e-9),
                           ("p", 1e-12), ("f", 1e-15)):
        # 999.9999 rounds to 1000 and belongs to the next prefix.
        if abs(float(f"{abs(value) / factor:.{digits}g}")) >= 1:
            return f"{value / factor:.{digits}g}{prefix}{unit}".replace("e+03", "000")
    return f"{value:.{digits}g}{unit}"


def rated_voltage(*texts: str) -> Optional[float]:
    """Return the voltage named in *texts*, such as 16 for ``"100nF 16V X7R"``.

    The first text that names one counts, and the lowest voltage in it.
    """
    for text in texts:
        found = [_number(m[1]) * {"k": 1e3, "m": 1e-3}.get(m[2] or "", 1.0) for m in _VOLTS.finditer(text)]
        found += [_number(f"{m[1]}.{m[2]}") for m in _VOLTS_INFIX.finditer(text)]
        if found:
            return min(found)
    return None


def tolerance(*texts: str) -> Optional[float]:
    """Return the tolerance named in *texts* as a fraction: 0.01 for ``"10k 1%"``."""
    for text in texts:
        if match := _PERCENT.search(text):
            return _number(match[1]) / 100
    return None


_RAIL = re.compile(
    rf"(?:^|[^A-Za-z0-9.])[+]?(?:(\d+)V(\d+)|({_NUMBER})V|V(?:CC|DD|IN|OUT|BUS|BAT)?[_-]?(\d+)V(\d+)|V(?:CC|DD|OUT)?[_-]?(\d+)[._](\d+))(?![0-9])",
    re.IGNORECASE,
)


def rail_voltage(net: str) -> Optional[float]:
    """Return the voltage a supply net has by its name, or ``None``.

    ``+3V3``, ``3.3V``, ``VCC_1V8`` and ``VDD_3.3`` name one, ``VCC`` and
    ``VBUS`` do not.  Ground nets are 0.
    """
    name = net.rsplit("/", 1)[-1]
    if is_ground(name):
        return 0.0
    match = _RAIL.search(name)
    if match is None:
        return None
    whole, part, plain, whole2, part2, whole3, part3 = match.groups()
    if plain:
        volts = _number(plain)
    else:
        volts = _number(f"{whole or whole2 or whole3}.{part or part2 or part3}")
    return -volts if name.startswith("-") else volts


_GROUND = re.compile(r"[ADPS]?GND[A-Z]{0,4}\d?|(?:[A-Z]+_)?GND(?:_\w+)?|V[SE][SE]A?|0V", re.IGNORECASE)


def is_ground(net: str) -> bool:
    """Say if a net is a ground by its name."""
    return bool(_GROUND.fullmatch(net.rsplit("/", 1)[-1]))
