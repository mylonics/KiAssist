"""How a pin is found by what somebody calls it."""

from __future__ import annotations

import pytest

from kiassist_utils.kicad.geometry import Pin
from kiassist_utils.kicad.symbol_items import EditError, pick_pin

NAMES = ("~{RESET}/PB5", "XTAL1/PB3", "I/O", "GND", "AREF/PB0", "PB1", "/CS", "VDD", "VDD/VREF", "TX/IO7", "TX/IO8")
PINS = [Pin(str(number), name, (0, number), (-1, 0), str(number)) for number, name in enumerate(NAMES, 1)]


def _found(wanted: str) -> str:
    return PINS[pick_pin(PINS, "U1", wanted)].name


@pytest.mark.parametrize(("wanted", "name"), [
    ("5", "AREF/PB0"), ("AREF/PB0", "AREF/PB0"), ("PB0", "AREF/PB0"), ("AREF", "AREF/PB0"), ("PB5", "~{RESET}/PB5"),
    ("VDD", "VDD"),  # the whole name comes first
    ("IO8", "TX/IO8"),
])
def test_by_number_name_or_function(wanted, name):
    assert _found(wanted) == name


@pytest.mark.parametrize("wanted", [
    "RESET", "CS",  # these pins are active low, and that may be a surprise
    "O", "PB", "pb0", "99",
])
def test_no_guessing(wanted):
    with pytest.raises(EditError, match=f"has no pin '{wanted}'"):
        _found(wanted)


def test_a_function_of_several_pins():
    with pytest.raises(EditError, match="several pins named TX. Use the number: 10, 11"):
        _found("TX")


def test_only_the_whole_name_of_a_sheet_pin():
    with pytest.raises(EditError):
        pick_pin(PINS, "The sheet A", "PB0", by_function=False)
