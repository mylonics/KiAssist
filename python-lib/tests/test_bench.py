"""Tests for where a board can be measured, and the plan for the first ones."""

from __future__ import annotations

import pytest

from kiassist_utils.kicad.bench import bench_plan, measuring_points, probe_for, programming_access

from .circuit_builder import chip, circuit, part
from .test_power_tree import BOARD


def step(plan, title):
    return next(step for step in plan.steps if step.title.startswith(title))


def test_supplies_without_a_place_to_measure():
    found, = measuring_points(BOARD).findings
    assert found.severity == "note" and found.nets == ("/BUCK", "/SENSORS")
    assert found.evidence == ("/BUCK, made by U1: only R1 pin 1", "/SENSORS, made by U3: only R3 pin 2")
    assert found.fix == "Add a test point to each of /BUCK and /SENSORS."


def test_a_test_point_is_enough():
    regulator = part("U1", "VI:power_in=+5V", "GND:power_in=GND", "VO:power_out=+3V3", value="AMS1117-3.3")
    bare = circuit(regulator, chip("U2"), part("C1", "+3V3", "GND", value="10uF"))
    found, = measuring_points(bare).findings
    assert found.fix == "Add a test point to +3V3, and one to the ground near them."
    ready = circuit(regulator, chip("U2"), part("TP1", "+3V3", lib_id="Connector:TestPoint"))
    report = measuring_points(ready)
    assert not report.findings and report.checked == ["Places to measure: 1 supply has a test point or connector"]


def test_the_best_place_on_a_net():
    parts = [part("C1", "+5V", "GND", value="100nF"), part("C2", "+5V", "GND", value="22uF"), part("R1", "+5V", "/A", value="1k")]
    assert str(probe_for(circuit(*parts), "+5V")) == "C2 pin 1"
    parts.append(part("J1", "GND", "+5V", lib_id="Connector:Conn_01x02"))
    assert str(probe_for(circuit(*parts), "+5V", {"J1": "back"})) == "J1 pin 2 (back)"
    parts.append(part("TP3", "+5V", lib_id="Connector:TestPoint"))
    assert str(probe_for(circuit(*parts), "+5V")) == "TP3"
    assert probe_for(circuit(chip("U1")), "+3V3") is None


@pytest.mark.parametrize("pins, value, word", [
    (("PA13:bidirectional=", "PA14:bidirectional=", "PA0:bidirectional=/X", "PB0:bidirectional="), "STM32F103C8T6", "SWDIO U2.3 (PA13) leads nowhere"),
    (("UPDI:bidirectional=", "PA0:bidirectional=/X", "PA1:bidirectional=/X", "PA2:bidirectional=/X"), "ATtiny1614", "UPDI U2.3 (UPDI) leads nowhere"),
])
def test_a_chip_without_a_programmer(pins, value, word):
    found, = programming_access(circuit(chip("U2", *pins, value=value))).findings
    assert found.severity == "warning" and found.references == ("U2",) and word in found.evidence[0]


def test_ways_to_program():
    swd = chip("U2", "PA13:bidirectional=/SWDIO", "PA14:bidirectional=/SWCLK", "PA0:bidirectional=", "PA1:bidirectional=",
               value="STM32F103C8T6")
    header = part("J3", "+3V3", "/IO", "GND", "/SWCLK", lib_id="Connector:Conn_01x04")
    report = programming_access(circuit(swd, header, part("R9", "/SWDIO", "/IO", value="22")))
    assert report.checked == ["Programming of U2 (STM32F103C8T6): SWD: SWDIO U2.3 (PA13) at J3 pin 2, SWCLK U2.4 (PA14) at J3 pin 4"]
    # This one starts from USB, so the debug pins may stay open.
    pico = chip("U3", "SWDIO:bidirectional=", "SWCLK:input=", "USB_DP:bidirectional=/DP", "USB_DM:bidirectional=/DM", value="RP2040")
    usb = part("J4", "/DP", "/DM", "GND", lib_id="Connector:USB_C_Receptacle")
    assert not programming_access(circuit(pico, usb)).findings
    # A chip KiAssist does not know well is no finding.
    odd = chip("U4", *(f"P{n}:bidirectional=/P{n}" for n in range(6)), value="PIC18F4550")
    assert "How U4 (PIC18F4550) is programmed" in programming_access(circuit(odd)).not_checked[0]


def test_from_the_input_to_the_last_supply():
    plan = bench_plan(BOARD, {"J2": "back"})
    assert [step.title for step in plan.steps] == [
        "Look at the board", "Resistance of the supplies", "First power", "Supplies, from the input on", "One thing after another",
    ]
    rows = step(plan, "Supplies").rows
    assert [row["supply"] for row in rows] == ["/VIN", "+12V", "/BUCK", "+3V3", "/SENSORS", "+1V8"]
    assert rows[3] == {
        "supply": "+3V3", "made by": "U2", "at": "J2 pin 1 (back)", "ground": "J1 pin 2", "expected": "3.3V (3.13V to 3.46V)",
        "if missing, check": "input /BUCK",
    }
    assert step(plan, "First power").rows == [{"supply": "/VIN", "connect at": "J1", "voltage": "12V"}]
    assert "Where +1V8 comes from: no part on the board makes it." in plan.open_questions
    assert "These stay empty: C4" in plan.steps[0].do
    text = plan.markdown("Board")
    assert text.startswith("# First tests of Board\n") and "| +3V3 | U2 | J2 pin 1 (back) |" in text


def test_lines_programmer_and_buses():
    plan = bench_plan(circuit(
        chip("U2", "PA13:bidirectional=/SWDIO", "PA14:bidirectional=/SWCLK", "BOOT0:input=/BOOT0", "NRST:input=/NRST",
             "PB7:bidirectional=/SDA", "PB6:bidirectional=/SCL", value="STM32F103C8T6"),
        chip("U5", "SDA:bidirectional=/SDA", "SCL:input=/SCL"),
        part("R1", "/BOOT0", "GND", value="10k"), part("R2", "/NRST", "+3V3", value="10k"),
        part("R3", "/SDA", "+3V3", value="4.7k"), part("R4", "/SCL", "+3V3", value="4.7k"),
        part("J1", "/SWDIO", "/SWCLK", "GND", "+3V3", lib_id="Connector:Conn_01x04"),
        part("Y1", "/OSC1", "/OSC2", value="8MHz", lib_id="Device:Crystal"),
    ))
    assert step(plan, "Reset").rows == [
        {"line": "U2.5 (BOOT0)", "at": "R1 pin 1", "expected": "low, R1 pulls it down"},
        {"line": "U2.6 (NRST)", "at": "R2 pin 1", "expected": "high, R2 pulls it to +3V3"},
    ]
    assert step(plan, "Programmer").rows[0]["at"] == "SWDIO J1 pin 1, SWCLK J1 pin 2"
    assert step(plan, "Clocks").rows[0]["clock"] == "Y1 (8MHz)"
    assert [row["line"] for row in step(plan, "I²C").rows] == ["/SDA", "/SCL"]
