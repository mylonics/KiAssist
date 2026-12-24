"""Tests for what the parts and nets of a design are, and for its power tree."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from kiassist_utils.kicad.circuit import read_circuit
from kiassist_utils.kicad.kinds import (
    chip_size, fets, is_rail, is_reference, joined, kind_of, led_poles, named_voltage, poles, rating_of, resistors_on,
    supply_pins, value_of,
)
from kiassist_utils.kicad.power_tree import feedbacks, pinout, power_tree, voltages

from .circuit_builder import chip, circuit, part

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"

#: 12 V through a fuse, down to 5 V, 3.3 V behind that, and a part of it switched.
BOARD = circuit(
    part("J1", "/VIN", "GND", lib_id="Connector:Barrel_Jack"),
    part("F1", "/VIN", "+12V", value="2A"),
    part("U1", "VIN:power_in=+12V", "GND:power_in=GND", "PH:output=/PH", "VSENSE:input=/FB", value="TPS54331"),
    part("L1", "/PH", "/BUCK", value="10uH"),
    part("R1", "/BUCK", "/FB", value="10k"), part("R2", "/FB", "GND", value="1.91k"),
    part("U2", "GND:power_in=GND", "VO:power_out=+3V3", "VI:power_in=/BUCK", value="AMS1117-3.3"),
    part("U3", "VIN:power_in=+3V3", "GND:power_in=GND", "VOUT:power_out=/SENSORS", "ON:input=/SENSORS_ON",
         value="TPS22918", description="Load switch"),
    chip("U4", "PB0:output=/SENSORS_ON", "SDA:bidirectional=/SDA", "NRST:input=", "PB1:bidirectional=/LED"),
    chip("U5", "SDA:bidirectional=/SDA", supply="/SENSORS"),
    part("R3", "/SDA", "/SENSORS", value="4.7k"),
    part("C1", "+3V3", "GND", value="10uF"), part("C2", "+3V3", "GND", value="100nF"),
    part("C3", "+3V3", "GND", value="?"), part("C4", "+3V3", "GND", value="100uF", dnp=True),
    part("J2", "+3V3", "/SDA", lib_id="Connector:Conn_01x02"),
    part("R4", "/LED", "/LED_A", value="1k"), part("D1", "K=GND", "A=/LED_A", lib_id="Device:LED"),
    chip("U6", supply="+1V8"),
)


def feeds(net: str, tree=None):
    rail = (tree or power_tree(BOARD)).rails[net]
    return [(feed.part, feed.kind, feed.sources, feed.certain) for feed in rail.feeds]


def test_which_part_makes_which_supply():
    assert feeds("/BUCK") == [("U1", "regulator", ("+12V",), True)]
    assert feeds("+3V3") == [("U2", "regulator", ("/BUCK",), True)]
    assert feeds("/SENSORS") == [("U3", "switch", ("+3V3",), True)]
    # That power comes in at the jack is usual, but the schematic does not say it.
    assert feeds("/VIN") == [("J1", "connector", (), False)]
    assert feeds("+12V") == [("F1", "fuse", ("/VIN",), False)]
    assert power_tree(BOARD).unfed() == ["+1V8"]


def test_voltages_and_where_they_are_from():
    rails = power_tree(BOARD).rails
    assert rails["/BUCK"].voltage.volts == pytest.approx(4.99, abs=0.01) and rails["/BUCK"].voltage.certain
    assert "R1 (10k) and R2 (1.91k)" in rails["/BUCK"].voltage.source
    assert (rails["+3V3"].voltage.volts, rails["+3V3"].voltage.source) == (3.3, "its name")
    assert rails["/SENSORS"].voltage is None or not rails["/SENSORS"].voltage.certain
    # Through a fuse it is the same, and a net named after a voltage has it.
    assert voltages(BOARD)["/VIN"].volts == 12


def test_loads_and_capacitors():
    rail = power_tree(BOARD).rails["+3V3"]
    assert rail.loads == {"U3": ["U3.1 (VIN)"], "U4": ["U4.1 (VDD)"]} and rail.connectors == ["J2"]
    assert rail.capacitance == pytest.approx(10.1e-6)
    assert (rail.capacitors, rail.unread) == (["C1", "C2"], ["C3"])


def test_as_a_dictionary():
    tree = json.loads(json.dumps(power_tree(BOARD).to_dict()))
    assert tree["without_source"] == ["+1V8"]
    rail = next(rail for rail in tree["rails"] if rail["net"] == "+3V3")
    assert rail["feeds"][0] == {
        "part": "U2", "value": "AMS1117-3.3", "kind": "regulator", "from": ["/BUCK"], "from_certain": True,
        "certain": True, "why": "U2.2 (VO) is a power output"}
    assert (rail["volts"], rail["volts_certain"], rail["capacitance_text"]) == (3.3, True, "10.1µF")


def test_two_sources_behind_diodes():
    both = circuit(
        part("J1", "VBUS", "GND", lib_id="Connector:USB_B_Micro"),
        part("BT1", "+=+BATT", "-=GND", lib_id="Device:Battery"),
        part("D1", "K=/VSYS", "A=VBUS", lib_id="Device:D_Schottky"),
        part("D2", "K=/VSYS", "A=+BATT", lib_id="Device:D_Schottky"),
        part("U1", "VI:power_in=/VSYS", "GND:power_in=GND", "VO:power_out=+3V3", value="XC6206P332MR"),
        # Lets the output run down into the input, and feeds nothing.
        part("D3", "K=/VSYS", "A=+3V3", lib_id="Device:D"), supplies=("VBUS", "+BATT"),
    )
    tree = power_tree(both)
    assert {(part, sources) for part, _, sources, _ in feeds("/VSYS", tree)} == {("D1", ("VBUS",)), ("D2", ("+BATT",))}
    assert feeds("+BATT", tree) == [("BT1", "battery", (), True)]
    assert [part for part, *_ in feeds("+3V3", tree)] == ["U1"]


def test_a_divider_that_cannot_be_calculated():
    def problem(*more, value="TPS54331", bottom="1.91k"):
        found = feedbacks(circuit(part("U1", "VIN:power_in=+12V", "FB:input=/FB", value=value),
                                  part("R1", "+5V", "/FB", value="10k"), part("R2", "/FB", "GND", value=bottom), *more))
        assert len(found) == 1 and found[0].volts is None
        return found[0].problem

    assert "reference voltage of LM12345 is not known" in problem(value="LM12345")
    assert "the value of R2 could not be read" in problem(bottom="adjust")
    assert "more than one net" in problem(part("R3", "/DAC", "/FB", value="47k"), part("U2", "OUT:output=/DAC"))
    assert "Q1 also acts on" in problem(part("Q1", "G=/BOOST", "S=GND", "D=/FB", lib_id="Transistor_FET:X"))


def test_pinout():
    rows = {row["name"]: row for row in pinout(BOARD.parts["U4"], BOARD)}
    assert rows["VDD"] == {"pin": "1", "name": "VDD", "kind": "power in", "net": "+3V3", "to": "supply, 3.3V"}
    assert rows["GND"]["to"] == "ground" and rows["NRST"]["to"] == "not connected"
    assert rows["SDA"]["to"] == "U5.3 (SDA); J2.2; R3 4.7k to SENSORS"
    assert rows["PB1"]["to"] == "R4 1k to LED_A"


@pytest.mark.parametrize("reference, more, kind", [
    ("R1", {}, "resistor"), ("RSENSE1", {}, "resistor"), ("C1", {}, "capacitor"),
    ("X1", {"lib_id": "Device:Crystal"}, "crystal"), ("U1", {"lib_id": "Oscillator:SG-8002"}, "oscillator"),
    ("D1", {"lib_id": "Device:D_Zener"}, "diode"),
    ("VR1", {}, "ic"), ("FB1", {}, "ferrite"), ("U7", {"footprint": "Connector_JST:JST_PH_2"}, "connector"),
    ("ZZ1", {}, "other"),
])


def test_kinds_of_parts(reference, more, kind):
    assert kind_of(part(reference, "/A", "/B", **more)) == kind


@pytest.mark.parametrize("text, value", [
    ("4k7", 4700), ("R_10k_0402", 10_000), ("C_22u_16V_0603", 22e-6), ("R0402_10K_1%_0.0625W", 10_000), ("10UF", 10e-6),
    ("1Meg", 1e6), ("R_Small", None), ("0402", 402),
])


def test_values_of_parts(text, value):
    assert value_of(part("R1", value=text)) == (None if value is None else pytest.approx(value))
    if value is None:
        assert value_of(part("R1", value=text, fields={"Val": "10K"})) == 10_000


def test_ratings_and_sizes():
    assert rating_of(part("C1", value="C_22u_16V_0603")) == (16, "value")
    assert rating_of(part("C1", value="1uF", fields={"Voltage": "25"})) == (25, "field")
    assert rating_of(part("C1", value="1uF", description="CAP CER 1UF 50V X7R")) == (50, "description")
    sizes = ("Resistor_SMD:R_0402_1005Metric", "x:CAPC1005X70N", "x:C0603", "Package_SO:SOIC-8", "x:R_2512_6332Metric")
    assert [chip_size(part("R1", footprint=name)) for name in sizes] == ["0402", "0402", "0603", "", "2512"]


@pytest.mark.parametrize("net, volts", [
    ("+3V3", 3.3), ("P3V3", 3.3), ("M12V_VME", -12), ("/power/+5V", 5), ("/VOUT_5V", 5),
    ("/I2C_SDA_1V8", None), ("/5V_EN", None), ("/PG_3V3", None), ("GND", None),
    ("Net-(U1-3V3)", None), ("/SPEED_12V_LIMIT", None),
])


def test_voltage_in_a_name(net, volts):
    assert named_voltage(net) == volts
    assert is_rail(circuit(part("R1", net, "GND")), net) == (volts is not None)


def test_the_negative_supply_is_no_ground():
    assert is_reference(circuit(part("U1", "VSS")), "VSS")
    assert not is_reference(circuit(part("U1", "VSS", "GND")), "VSS")


def test_nets_joined_by_parts_in_series():
    board = circuit(
        part("R1", "/A", "/B", value="0R"), part("FB1", "/B", "/C"), part("R2", "/C", "/D", value="10k"),
        part("JP1", "/A", "/E", lib_id="Jumper:SolderJumper_2_Open"), part("R3", "/A", "+5V", value="0R"),
        part("R4", "+5V", "/F", value="0R"),
    )
    # What hangs on the other side of a supply is another circuit.
    assert set(joined(board, "/A")) == {"/A", "/B", "/C", "+5V"}


def test_a_resistor_network():
    pins = ("R1.1=/SDA", "R1.2=+3V3", "R2.1=/SCL", "R2.2=+3V3")
    network = part("RN1", *pins, value="4x4.7k", lib_id="Device:R_Pack02")
    links = resistors_on(circuit(network), "/SDA")
    assert [(link.ohms, link.net) for link in links] == [(4700, "+3V3")]


def test_pins_of_parts():
    capacitor = part("C1", "+5V", "GND", lib_id="Device:C_Polarized")
    assert [pin.net for pin in poles(capacitor)] == ["+5V", "GND"]
    assert poles(part("C1", "+5V", "GND")) is None
    colours = part("D1", "A=+5V", "RK=/R", "GK=/G", "BK=/B", lib_id="Device:LED_RGB")
    assert [cathode.net for _, cathode in led_poles(colours)] == ["/R", "/G", "/B"]
    pair = part("Q1", "G1=/A", "S1=GND", "D1=/B", "G2=/C", "S2=GND", "D2=/D", lib_id="Transistor_FET:X")
    assert [(fet.gate.net, fet.drain.net) for fet in fets(pair)] == [("/A", "/B"), ("/C", "/D")]
    converted = part("U1", "VCC:unspecified=+5V", "GND:unspecified=GND", "OUT:unspecified=/OUT")
    assert [pin.name for pin in supply_pins(converted)] == ["VCC"]


@pytest.mark.kicad
def test_power_tree_of_a_schematic(tmp_path):
    shutil.copytree(REFERENCE, tmp_path / "kicad11")
    design = read_circuit(tmp_path / "kicad11" / "kicad11.kicad_sch")
    rail = power_tree(design).rails["+5V"]
    assert [(feed.part, feed.kind, feed.certain) for feed in rail.feeds] == [("J1", "connector", False)]
    assert list(rail.loads) == ["U1"]
    assert any(row["to"] == "supply, 5V" for row in pinout(design.parts["U1"], design))
