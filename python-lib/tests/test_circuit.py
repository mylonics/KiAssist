"""Tests for reading values, the circuit and the findings of a review."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from kiassist_utils.kicad.circuit import Circuit, Part, Pin, read_circuit
from kiassist_utils.kicad.findings import Dismissals, Finding, Report
from kiassist_utils.kicad.values import (
    format_value, is_ground, parse_value, rail_voltage, rated_voltage, tolerance,
)

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"


@pytest.mark.parametrize("text, value", [
    ("4k7", 4700), ("4.7k", 4700), ("4,7 kOhm", 4700), ("4700", 4700), ("2R2", 2.2), ("0R", 0), ("10R", 10),
    ("100nF 16V X7R", 100e-9), ("100n", 100e-9), ("4u7F", 4.7e-6), ("22µF", 22e-6), ("0.1uF", 0.1e-6),
    ("10M", 10e6), ("10m", 0.01), ("10mH", 0.01), ("8MHz", 8e6), ("32.768kHz", 32768), ("10k/1%", 10_000), ("10k 1%", 10_000), ("4k7 1%", 4700),
    ("100n 16V", 100e-9), ("100 1%", 100),
    ("10uH", 10e-6), ("300ns", 300e-9), ("LM358", None), ("DNP", None), ("", None), ("1N4148", None), ("BC547", None),
    ("2N7002", None),
])


def test_parse_value(text, value):
    assert parse_value(text) == (None if value is None else pytest.approx(value))


def test_format_value():
    assert [format_value(v, "Ω") for v in (4700, 1e6, 0.5, 999.99, 0, 330)] == ["4.7kΩ", "1MΩ", "500mΩ", "1kΩ", "0Ω", "330Ω"]
    assert format_value(1e-7, "F") == "100nF" and format_value(31623, digits=4) == "31.62k"


def test_ratings():
    assert rated_voltage("100nF", "0402, 16V, X7R") == 16
    assert rated_voltage("6V3") == 6.3 and rated_voltage("2kV") == 2000 and rated_voltage("10V/25V") == 10
    assert rated_voltage("100nF", "LM7805", "3V3_reg") is None
    assert tolerance("10k", "1%") == pytest.approx(0.01) and tolerance("10k") is None


@pytest.mark.parametrize("net, volts", [
    ("+3V3", 3.3), ("+3.3V", 3.3), ("/power/+5V", 5), ("VCC_1V8", 1.8), ("VDD_3.3", 3.3), ("-12V", -12), ("GND", 0),
    ("AGND", 0), ("VSS", 0), ("VCC", None), ("VBUS", None), ("/SDA", None), ("+BATT", None), ("Net-(R1-Pad1)", None),
])


def test_rail_voltage(net, volts):
    assert rail_voltage(net) == volts
    assert is_ground(net) == (volts == 0)


def part(reference: str, *nets: str, **more) -> Part:
    return Part(reference, pins=[Pin(reference, str(n), net=net) for n, net in enumerate(nets, 1)], **more)


def test_circuit():
    circuit = Circuit([
        part("U1", "/SDA", "+3V3", "GND"), part("R10", "/SDA", "+3V3", value="4k7"), part("R2", "/SDA", "/SDA_EXT"),
        part("R3", "/SDA", "VSYS", dnp=True),
    ], supplies=["VSYS"])
    assert list(circuit.parts) == ["R2", "R3", "R10", "U1"]
    assert [(p.reference, net) for p, net in circuit.between("/SDA", "R")] == [("R2", "/SDA_EXT"), ("R10", "+3V3")]
    assert circuit.supplies() == ["+3V3", "VSYS"] and circuit.is_ground("GND")
    assert circuit.parts["R3"].field_named("MPN") == ""
    assert Part("C1", fields={"Mfr. Part #": "X", "LCSC": "C1"}).field_named("mpn", "mfr part") == "X"


def test_report_keeps_the_worst_first_and_each_once():
    low = Finding("a", "warning", "one", references=("R1",))
    high = Finding("b", "error", "two", nets=("GND",))
    report = Report([low, high, Finding("a", "warning", "one, worded differently", references=("R1",))])
    assert report.sorted_findings() == [high, low]


def test_dismissals_are_kept_with_the_project(tmp_path):
    finding = Finding("i2c-pull-ups", "warning", "No pull-ups on SDA", nets=("/SDA",))
    other = Finding("i2c-pull-ups", "warning", "No pull-ups on SCL", nets=("/SCL",))
    Dismissals(tmp_path).dismiss(finding.id, finding.message, " They are on the other board ")
    kept, dismissed = Dismissals(tmp_path).split([finding, other])
    assert kept == [other]
    assert [(d["message"], d["reason"]) for d in dismissed] == [(finding.message, "They are on the other board")]
    Dismissals(tmp_path).restore(finding.id)
    assert Dismissals(tmp_path).split([finding, other]) == ([finding, other], [])


def test_unreadable_dismissals_do_not_stop_a_review(tmp_path):
    (tmp_path / ".kiassist").mkdir()
    (tmp_path / ".kiassist" / "review.json").write_text("not json")
    assert Dismissals(tmp_path).all() == {}


@pytest.mark.kicad
def test_reads_the_circuit_from_kicad(tmp_path):
    folder = tmp_path / "kicad11"
    shutil.copytree(REFERENCE, folder)
    circuit = read_circuit(folder / "kicad11.kicad_pcb")  # the schematic next to the board
    r1 = circuit.parts["R1"]
    assert (r1.value, r1.prefix) == ("10k", "R")
    assert "+5V" in circuit.supplies() and circuit.is_supply("GND")
    amplifier = next(p for p in circuit.parts.values() if p.prefix == "U")
    assert any(pin.kind == "power_in" and circuit.is_supply(pin.net) for pin in amplifier.pins)
    assert {"input", "output"} <= {pin.kind for pin in amplifier.pins}
    assert not any(net.startswith("unconnected-") for net in circuit.nets)
