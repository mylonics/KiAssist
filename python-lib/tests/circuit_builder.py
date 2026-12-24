"""Short descriptions of circuits, for the tests of what reads them."""

from __future__ import annotations

from kiassist_utils.kicad.circuit import Circuit, Part, Pin


def part(reference: str, *pins: str, **more) -> Part:
    """Build a part from its pins: ``"/SDA"`` is a net, ``"VDD:power_in=+3V3"`` a name, kind and net."""
    found = []
    for number, text in enumerate(pins, 1):
        about, _, net = text.rpartition("=")
        name, _, kind = about.partition(":")
        found.append(Pin(reference, str(number), name, kind or "passive", net))
    more.setdefault("lib_id", {"R": "Device:R", "C": "Device:C", "L": "Device:L"}.get(reference[0], ""))
    return Part(reference, pins=found, **more)


def circuit(*parts: Part, supplies: tuple = ()) -> Circuit:
    return Circuit(parts, supplies)


def chip(reference: str, *pins: str, supply: str = "+3V3", **more) -> Part:
    """Build an IC with its supply and ground."""
    return part(reference, f"VDD:power_in={supply}", "GND:power_in=GND", *pins, **more)
