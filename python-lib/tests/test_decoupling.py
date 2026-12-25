"""The capacitor at each supply pin, from the board file alone."""

from __future__ import annotations

import pytest

from kiassist_utils.kicad.decoupling import circuit_of_board, supply_pin_capacitors
from kiassist_utils.kicad.session import KiCadError
from kiassist_utils.kicad_parser.pcb import PCBBoard

Pads = dict[str, tuple[float, float, str, str, str]]


def _part(name: str, pads: Pads, lib: str = "Package_SO:SOIC-8", value: str = "", side: str = "F", dnp: bool = False) -> str:
    """A part at 0, 0, so that the places of its pads are those on the board."""
    shapes = " ".join(
        f'(pad "{number}" smd rect (at {x} {y}) (size 0.5 0.5) (layers "{side}.Cu") (net "{net}")'
        f'{f" (pinfunction {chr(34)}{function}{chr(34)})" if function else ""} (pintype "{kind}"))'
        for number, (x, y, net, function, kind) in pads.items()
    )
    return (
        f'(footprint "{lib}" (layer "{side}.Cu") (at 0 0) {"(attr smd dnp)" if dnp else ""} '
        f'(property "Reference" "{name}") (property "Value" "{value}") {shapes})'
    )


def _chip(name: str, **nets: tuple[float, float, str]) -> str:
    pads: Pads = {str(n): (x, y, net, pin, "power_in") for n, (pin, (x, y, net)) in enumerate(nets.items(), 1)}
    return _part(name, {**pads, "99": (0, 50, "GND", "GND", "power_in")}, value="MCU")


def _capacitor(name: str, x: float, y: float, net: str = "+3V3", ground: str = "GND", **more) -> str:
    return _part(name, {"1": (x, y, net, "", "passive"), "2": (x + 1, y, ground, "", "passive")}, "Capacitor_SMD:C_0402", "100nF", **more)


def _board(*items: str) -> PCBBoard:
    return PCBBoard.from_text(f'(kicad_pcb (version 20260101) (layers (0 "F.Cu" signal) (2 "B.Cu" signal)) {" ".join(items)})')


def test_every_supply_pin_gets_its_closest_capacitor():
    found = supply_pin_capacitors(_board(
        _chip("U1", VDD1=(0, 0, "+3V3"), VDD2=(20, 0, "+3V3"), VCORE=(40, 0, "VCORE")),
        _capacitor("C1", 0, 2), _capacitor("C2", 20, 5, side="B"), _capacitor("C3", 0, 90, "+5V"),
    ))
    assert (found["supply_pins"], found["parts"], found["pins_without_a_close_capacitor"]) == (3, 1, 2)
    assert found["too_far"] == [{
        "part": "U1 MCU", "net": "+3V3", "pins": [{"pin": "U1.2 (VDD2)", "mm": 5, "capacitor": "C2 100nF, on the other side"}],
    }]
    assert found["no_capacitor_to_ground"] == [{"part": "U1 MCU", "net": "VCORE", "pins": "U1.3 (VCORE)"}]
    assert found["close"] == ["U1 +3V3: 1 pin, 2.0 mm to C1"]


def test_the_limit_decides_what_is_close():
    board = _board(_chip("U1", VDD=(0, 0, "+3V3")), _capacitor("C1", 0, 4))
    assert supply_pin_capacitors(board)["pins_without_a_close_capacitor"] == 1
    assert supply_pin_capacitors(board, limit=4)["pins_without_a_close_capacitor"] == 0
    with pytest.raises(KiCadError, match="above 0"):
        supply_pin_capacitors(board, limit=0)


def test_only_populated_capacitors_to_ground_count():
    found = supply_pin_capacitors(_board(
        _chip("U1", VDD=(0, 0, "+3V3")),
        _capacitor("C1", 0, 1, dnp=True), _capacitor("C2", 0, 1, ground="SIGNAL"), _capacitor("C3", 0, 8),
    ))
    assert found["too_far"][0]["pins"][0]["capacitor"] == "C3 100nF"


def test_which_parts_are_looked_at():
    board = _board(
        _chip("U1", VDD=(0, 0, "+3V3")), _chip("U2", VDD=(50, 0, "+3V3")),
        _part("J1", {"1": (9, 9, "+3V3", "Pin_1", "passive")}, "Connector_PinHeader_2.54mm:PinHeader_1x01"), _capacitor("C1", 0, 1),
    )
    assert supply_pin_capacitors(board)["parts"] == 2
    asked = supply_pin_capacitors(board, ["U2"])
    assert (asked["supply_pins"], asked["pins_without_a_close_capacitor"]) == (1, 1)
    assert supply_pin_capacitors(board, ["J1"])["no_supply_pin_known"] == "J1"
    with pytest.raises(KiCadError, match="no part U7"):
        supply_pin_capacitors(board, ["U7"])


def test_a_large_board_is_summed_up():
    pins = {f"VDD{n}": (n * 10, 0, "+3V3") for n in range(1, 10)}
    board = _board(*(_chip(f"U{n}", **pins) for n in range(1, 16)), _capacitor("C1", 0, 0))
    found = supply_pin_capacitors(board)
    assert (found["supply_pins"], found["pins_without_a_close_capacitor"]) == (135, 135)
    assert len(found["too_far"]) == 10 and found["not_shown"].startswith("5 more nets of parts")
    # The worst pins are named, the others counted.
    assert [pin["mm"] for pin in found["too_far"][0]["pins"]] == [90, 80, 70, 60, 50, 40]
    assert found["too_far"][0]["more"] == "3 more pins, 10.0 to 30.0 mm"
    assert len(supply_pin_capacitors(board, ["U1"])["too_far"][0]["pins"]) == 9


def test_a_board_says_what_its_pins_are():
    circuit = circuit_of_board(_board(_part("U1", {
        "1": (0, 0, "+3V3", "VDD", "power_in"), "2": (1, 0, "unconnected-(U1-NC-Pad2)", "NC", "no_connect"),
        "3": (2, 0, "/CS", "CS", "input+no_connect"),
    })))
    assert [(pin.number, pin.name, pin.kind, pin.net) for pin in circuit.parts["U1"].pins] == [
        ("1", "VDD", "power_in", "+3V3"), ("2", "NC", "no_connect", ""), ("3", "CS", "input", "/CS"),
    ]
