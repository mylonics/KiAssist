"""Tests for the electrical rules.

Each rule sees three circuits: one with the fault, one that is right, and one
that only looks like the fault.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from kiassist_utils.kicad import rules
from kiassist_utils.kicad.circuit import read_circuit
from kiassist_utils.kicad.rules import RULES, check_circuit

from .circuit_builder import chip, circuit, part

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"

C1 = part("C1", "+3V3", "GND", value="100nF 16V")
#: Brings in the supplies, so that no rule misses their source.
J9 = part("J9", "+3V3", "+5V", "+12V", "-12V", "GND", lib_id="Connector:Conn_01x05")
C5 = part("C5", "+5V", "GND", value="100nF 16V")
#: So that every chip can have a capacitor of its own.
MORE = [part(f"C{number}", net, "GND", value="100nF 16V") for number, net in ((97, "+3V3"), (98, "+3V3"), (99, "+1V8"))]


def r(reference: str, a: str, b: str, value: str = "10k", **more):
    return part(reference, a, b, value=value, **more)


def bus(reference: str, *more: str):
    return chip(reference, "SDA:bidirectional=/SDA", "SCL:bidirectional=/SCL", *more)


def regulator(output: str, value: str = "TPS54331", feedback: str = "VSENSE"):
    """A step-down converter with a divider for 3.27 V, if its reference is 0.8 V."""
    return [
        part("U1", "VIN:power_in=+12V", "GND:power_in=GND", "PH:output=/PH", f"{feedback}:input=/FB", value=value),
        part("L1", "/PH", output, value="10uH"), r("R1", output, "/FB"),
        r("R2", "/FB", "GND", "3.24k"), part("C1", "+12V", "GND", value="10uF 25V"),
    ]


def amplifier(minus: str, plus: str):
    """An amplifier with a gain of 11, if */FB* is its - input."""
    return [
        part("U1", "V+:power_in=+5V", "V-:power_in=GND", "~:output=/OUT", f"-:input={minus}", f"+:input={plus}",
             lib_id="Amplifier_Operational:MCP6001"),
        r("R1", "/OUT", "/FB", "100k"), r("R2", "/FB", "GND"), C5, part("J2", "/IN", "/OUT", lib_id="Connector:Conn_01x02"),
    ]


def led(anode: str, cathode: str, **more):
    return part("D1", f"K={cathode}", f"A={anode}", lib_id="Device:LED", **more)


def crystal(*caps, chip_name: str = "STM32F103C8Tx", **more):
    return [
        chip("U1", "OSC_IN:input=/OSC_IN", "OSC_OUT:output=/OSC_OUT", value=chip_name), C1,
        part("Y1", "/OSC_IN", "/OSC_OUT", lib_id="Device:Crystal", value="8MHz", **more),
        *(part(f"C{n}", net, "GND", value=value) for n, (net, value) in enumerate(caps, 10)),
    ]


def usb(cc1: str, cc2: str):
    return part("J1", "VBUS=VBUS", "GND=GND", f"CC1={cc1}", f"CC2={cc2}", lib_id="Connector:USB_C_Receptacle")


def fet(gate: str, source: str = "GND", reference: str = "Q1", **more):
    return part(reference, f"G:input={gate}", f"S={source}", f"D=/LOAD_{reference}", lib_id="Transistor_FET:X", **more)


PULL_UPS = [r("R1", "/SDA", "+3V3", "4.7k"), r("R2", "/SCL", "+3V3", "4.7k")]
NUMBER = {"MPN": "RC0402FR-0710KL"}
SOCKET_LOAD = [part("J2", "VBUS", "GND", lib_id="Connector:Conn_01x02")]

#: Rule, severity, the wrong circuit, the right one, and the one that only looks wrong.
CASES = [
    ("i2c-pull-ups", "warning",
     [bus("U1"), bus("U2")],
     [bus("U1"), bus("U2"), *PULL_UPS],
     [bus("U1"), bus("U2"), part("J1", "/SDA", "/SCL", lib_id="Connector:Conn_01x02")]),
    ("i2c-pull-up-supplies", "error",
     [bus("U1"), bus("U2"), *PULL_UPS, r("R3", "/SDA", "+5V", "4.7k")],
     [bus("U1"), bus("U2"), *PULL_UPS, r("R3", "/SDA", "+3V3", "4.7k")],
     # A resistor from 5 V to another line is no pull-up of this bus.
     [bus("U1"), bus("U2"), *PULL_UPS, r("R3", "/ALERT", "+5V", "4.7k")]),
    ("i2c-pull-up-value", "warning",
     [bus("U1"), bus("U2"), r("R1", "/SDA", "+3V3", "100k"), PULL_UPS[1]],
     [bus("U1"), bus("U2"), r("R1", "/SDA", "+3V3", "1.5k"), PULL_UPS[1]],
     # Alone on its lines, the chip uses them for something else.
     [bus("U1"), r("R1", "/SDA", "+3V3", "200k"), r("R2", "/SCL", "+3V3", "200k")]),
    ("open-drain-pull-up", "warning",
     [chip("U1", "INT:open_collector=/INT"), chip("U2", "IRQ:input=/INT")],
     [chip("U1", "INT:open_collector=/INT"), chip("U2", "IRQ:input=/INT"), r("R1", "/INT", "+3V3")],
     # A microcontroller can have the pull-up inside.
     [chip("U1", "INT:open_collector=/INT"), chip("U2", "PA3:bidirectional=/INT")]),
    ("floating-control-pin", "error",
     [chip("U1", "EN:input=/EN", value="ESP32-WROOM-32E"), part("C2", "/EN", "GND", value="1uF")],
     [chip("U1", "EN:input=/EN", value="ESP32-WROOM-32E"), part("C2", "/EN", "GND", value="1uF"),
      r("R1", "/EN", "+3V3")],
     # Many regulators pull their enable pin up inside.
     [chip("U1", "EN:input=/EN", value="TPS54331"), part("C2", "/EN", "GND", value="10nF")]),
    ("switched-off", "error",
     [chip("U1", "EN:input=GND", value="AP2112K-3.3")],
     [chip("U1", "EN:input=+3V3", value="AP2112K-3.3")],
     # Of two channels one is not used, and a jumper can switch the other chip on.
     [chip("U1", "EN1:input=+3V3", "EN2:input=GND"), chip("U2", "EN:input=/EN"), r("R1", "/EN", "GND"),
      part("JP1", "/EN", "+3V3", lib_id="Jumper:Jumper_2_Open")]),
    ("positive-feedback", "warning",
     amplifier("/IN", "/FB"),
     amplifier("/FB", "/IN"),
     # The other way round for its current source, over the transistor.
     [*amplifier("/IN", "/FB"), part("Q1", "B:input=/OUT", "C=+5V", "E=/IN", lib_id="Transistor_BJT:X")]),
    ("feedback-voltage", "error", regulator("+5V"), regulator("+3V3"), regulator("+5V", "XYZ1234", "FB")),
    ("capacitor-voltage", "error",
     [part("C2", "+12V", "GND", value="10uF 6.3V")],
     [part("C2", "+12V", "GND", value="10uF 25V")],
     [part("C2", "+12V", "+5V", value="10uF 10V")]),
    ("missing-decoupling", "warning",
     [chip("U1", supply="+5V"), part("C5", "+5V", "GND", value="100nF 16V", dnp=True)],
     [chip("U1", supply="+5V"), C5],
     # The capacitor is behind the ferrite, at the chip.
     [chip("U1", supply="/VDDA"), part("FB1", "+5V", "/VDDA"), part("C5", "/VDDA", "GND", value="100nF")]),
    ("shared-decoupling", "note",
     [chip("U1", supply="+5V"), chip("U2", supply="+5V"), C5],
     [chip("U1", supply="+5V"), chip("U2", supply="+5V"), C5, part("C6", "+5V", "GND", value="10uF 16V")],
     # A part against ESD draws nothing.
     [chip("U1", supply="+5V"), chip("U2", supply="+5V", value="USBLC6-2SC6"), C5]),
    ("unfed-supply", "warning",
     [chip("U1", supply="+1V8"), part("C6", "+1V8", "GND", value="100nF 16V")],
     [chip("U1", supply="+1V8"), part("C6", "+1V8", "GND", value="100nF 16V"), C5,
      part("U2", "VIN:power_in=+5V", "GND:power_in=GND", "VOUT:power_out=+1V8"), part("TP1", "+1V8")],
     # Comes out of the chip itself, for its capacitor.
     [chip("U1", "VDDCORE:power_in=+1V8"), part("C6", "+1V8", "GND", value="100nF 16V")]),
    ("joined-supplies", "error",
     [r("R1", "+3V3", "+5V", "0R")],
     [r("R1", "+3V3", "/3V3_AUX", "0R")],
     [r("R1", "+3V3", "+5V", "10k"), r("R2", "+3V3", "+5V", "0R", dnp=True),
      part("JP1", "+3V3", "+5V", lib_id="Jumper:SolderJumper_2_Open")]),
    ("resistor-power", "error",
     [r("R1", "+5V", "GND", "10R", footprint="Resistor_SMD:R_0402_1005Metric")],
     [r("R1", "+5V", "GND", "1k", footprint="Resistor_SMD:R_0402_1005Metric")],
     [r("R1", "+5V", "GND", "10R", footprint="Resistor_THT:R_Axial", fields={"Power": "5W"})]),
    ("led-current-limit", "error",
     [led("+5V", "GND")],
     [led("Net-(D1-A)", "GND"), r("R1", "+5V", "Net-(D1-A)", "1k")],
     # An LED driver sets the current itself.
     [led("+5V", "/LED1"), chip("U1", "OUT1:output=/LED1", value="TLC5947"), C1]),
    ("led-current-limit", "error",
     [led("/LED", "GND"), chip("U1", "PB1:bidirectional=/LED", value="ATtiny85")],
     [led("Net-(D1-A)", "GND"), r("R1", "/LED", "Net-(D1-A)", "1k"), chip("U1", "PB1:bidirectional=/LED", value="ATtiny85")],
     [led("/LED", "GND"), chip("U1", "P1:output=/LED", description="LED driver with constant current")]),
    ("led-current", "warning",
     [led("Net-(D1-A)", "GND", value="red"), r("R1", "+12V", "Net-(D1-A)", "100R")],
     [led("Net-(D1-A)", "GND", value="red"), r("R1", "+12V", "Net-(D1-A)", "2.2k")],
     # From an unnamed supply it may be anything.
     [led("Net-(D1-A)", "GND", value="red"), r("R1", "/UNREGULATED", "Net-(D1-A)", "100R")]),
    ("reversed-part", "error",
     [part("C2", "GND", "+5V", value="100uF 16V", lib_id="Device:C_Polarized")],
     [part("C2", "+5V", "GND", value="100uF 16V", lib_id="Device:C_Polarized")],
     # On a negative supply the plus belongs to ground, and a clamp diode blocks.
     [part("C2", "GND", "-12V", value="100uF 16V", lib_id="Device:C_Polarized"),
      part("D2", "K=+12V", "A=GND", lib_id="Device:D_TVS")]),
    ("crystal-load", "warning",
     crystal(("/OSC_IN", "18pF"), description="load 12pF"),
     crystal(("/OSC_IN", "18pF"), ("/OSC_OUT", "18pF"), description="load 12pF"),
     crystal(chip_name="nRF52832")),  # which has them inside
    ("usb-c-cc", "error",
     [usb("/CC", "/CC"), r("R1", "/CC", "GND", "5.1k"), *SOCKET_LOAD],
     [usb("/CC1", "/CC2"), r("R1", "/CC1", "GND", "5.1k"), r("R2", "/CC2", "GND", "5.1k"), *SOCKET_LOAD],
     [usb("/CC1", "/CC2"), chip("U1", "CC1:bidirectional=/CC1", "CC2:bidirectional=/CC2", value="FUSB302"), C1,
      *SOCKET_LOAD]),
    ("mosfet-gate", "warning",
     [chip("U1", "PA1:bidirectional=/LOAD_EN"), fet("/LOAD_EN")],
     [chip("U1", "PA1:bidirectional=/LOAD_EN"), fet("/LOAD_EN"), r("R1", "/LOAD_EN", "GND", "100k")],
     [chip("U1", "OUT:output=/LOAD_EN", value="UCC27517"), fet("/LOAD_EN")]),
    ("part-number-values", "error",
     [r("R1", "/A", "/B", "10k", fields=NUMBER), r("R2", "/B", "/C", "4.7k", fields=NUMBER)],
     [r("R1", "/A", "/B", "10k", fields=NUMBER), r("R2", "/B", "/C", "10 kOhm", fields=NUMBER)],
     [r("R1", "/A", "/B", "10k", fields={"MPN": "TBD"}), r("R2", "/B", "/C", "4.7k", fields={"MPN": "TBD"})]),
]


def reviewed(parts):
    known = {one.reference for one in parts}
    others = [one for one in (J9, C1, *MORE) if one.reference not in known]
    return check_circuit(circuit(*parts, *others, supplies=("VBUS",)))


@pytest.mark.parametrize("rule, severity, wrong, right, alike", CASES, ids=[case[0] for case in CASES])
def test_rule(rule, severity, wrong, right, alike):
    findings = reviewed(wrong).findings
    assert [(finding.rule, finding.severity) for finding in findings] == [(rule, severity)]
    finding = findings[0]
    assert finding.evidence and finding.fix and (finding.references or finding.nets)
    assert reviewed(right).findings == []
    assert reviewed(alike).findings == []


def texts(parts, rule: str = "") -> str:
    """Return what a review says about *parts*, or only the findings of one rule."""
    report = reviewed(parts)
    if rule:
        found = [f for f in report.findings if f.rule == rule]
        return "\n".join(f"{f.severity} {f.message} {' '.join(f.evidence)} {f.fix}" for f in found)
    return "\n".join(report.not_checked)


def test_what_is_not_sure_is_said():
    cases = {case[0]: case[4] for case in CASES}
    assert "/SDA (goes to J1)" in texts(cases["i2c-pull-ups"])
    assert "U1.3 (EN)" in texts(cases["floating-control-pin"])
    assert "reference voltage of XYZ1234 is not known" in texts(cases["feedback-voltage"])
    assert "Source of +1V8" in texts(cases["unfed-supply"])
    assert "Current of the LEDs D1" in texts(cases["led-current"])
    assert "right only if U1 has them inside" in texts(cases["crystal-load"])
    assert "Voltage rating of C2: no rating given" in texts([part("C2", "+5V", "GND", value="10uF")])


def test_i2c_lines():
    # A small resistor in series, a pull-up behind a jumper, and an SPI display that calls its lines SDA and SCL.
    split = [bus("U1"), chip("U2", "SDA:bidirectional=/SDA_R", "SCL:input=/SCL"),
             r("R3", "/SDA", "/SDA_R", "33R"), *PULL_UPS]
    behind = [bus("U1"), bus("U2"), r("R1", "/SDA", "/PULLUP", "4.7k"), r("R2", "/SCL", "/PULLUP", "4.7k"),
              part("JP1", "/PULLUP", "+3V3", lib_id="Jumper:SolderJumper_2_Bridged")]
    display = [chip("U1", "SDA:input=/MOSI", "SCL:input=/SCK", "CS:input=/CS"),
               chip("U2", "PA5:output=/SCK", "PA7:output=/MOSI")]
    for parts in (split, behind, display):
        assert reviewed(parts).findings == []
    strong = [bus("U1"), bus("U2"), r("R1", "/SDA", "+3V3", "330R"), PULL_UPS[1]]
    assert "sink" in texts(strong, "i2c-pull-up-value")


def test_the_divider_of_a_regulator():
    assert "sets 3.27V" in texts(regulator("+5V"), "feedback-voltage")
    behind = [*regulator("/BUCK_OUT"), part("FB1", "/BUCK_OUT", "+5V")]
    assert "/BUCK_OUT, which is joined to +5V" in texts(behind, "feedback-voltage")
    # The reference of an LM317 sits on top of the adjust pin: 1.25 V * (1 + 720 / 240) = 5 V.
    linear = [part("U1", "ADJ:input=/ADJ", "VO:power_out=+5V", "VI:power_in=+12V", value="LM317"),
              r("R1", "+5V", "/ADJ", "240R"), r("R2", "/ADJ", "GND", "720R"),
              part("C2", "+12V", "GND", value="10uF 25V")]
    assert reviewed(linear).findings == []
    assert any("set 5V with a reference of 1.25V" in text for text in reviewed(linear).checked)


def test_a_rating_with_little_margin_is_a_warning():
    assert texts([part("C2", "+5V", "GND", value="10uF 5V")], "capacitor-voltage").startswith("warning")
    assert "at least 10V" in texts([part("C2", "+5V", "GND", value="10uF 4V")], "capacitor-voltage")


def test_a_supply_with_two_spellings():
    parts = [chip("U1", supply="+3.3V"), part("C6", "+3.3V", "GND", value="100nF 16V")]
    assert "Maybe it is meant to be +3V3" in texts(parts, "unfed-supply")


def test_the_level_that_stops_a_chip():
    held = [chip("U1", "~{RESET}:input=/RESET"), r("R1", "/RESET", "GND")]
    assert "U1.3 (RESET) is on /RESET, with nothing but a resistor" in texts(held, "switched-off")
    assert "always high" in texts([chip("U1", "~{EN}:input=+3V3")], "switched-off")
    # A plain name does not say which level stops it, and something can still release this one.
    for parts in ([chip("U1", "SHDN:input=GND")], [*held, part("J2", "/RESET", "GND", lib_id="Connector:Conn_01x02")]):
        assert reviewed(parts).findings == []


def test_two_amplifiers_in_one_box():
    def dual(minus, plus):
        return [
            part("U1", "V+:power_in=+5V", "V-:power_in=GND", "OUTA:output=/A", "-INA:input=/A", "+INA:input=/IN",
                 "OUTB:output=/B", f"-INB:input={minus}", f"+INB:input={plus}", value="TLV9002", description="Dual op amp"),
            r("R1", "/B", "/FB"), r("R2", "/FB", "GND"), C5, part("J2", "/IN", "/B", lib_id="Connector:Conn_01x02"),
        ]
    assert "U1.6 (OUTB) on /B reaches U1.8 (+INB) on /FB through R1" in texts(dual("/IN", "/FB"), "positive-feedback")
    assert "Feedback of 2 amplifiers goes to the - input" in reviewed(dual("/FB", "/IN")).checked


def test_a_crystal_and_its_capacitors():
    differ = crystal(("/OSC_IN", "10pF"), ("/OSC_OUT", "33pF"))
    assert "differ: 10pF and 33pF" in texts(differ, "crystal-load")
    far = crystal(("/OSC_IN", "47pF"), ("/OSC_OUT", "47pF"), fields={"CL": "8"})
    assert "made for a load of 8pF, but gets 25.5pF to 30.5pF" in texts(far, "crystal-load")
    assert "has no load capacitors" in texts(crystal(), "crystal-load")
    assert "add the load capacitance as a field CL" in texts(crystal(("/OSC_IN", "18pF"), ("/OSC_OUT", "18pF")))


def test_an_led_at_a_chip_that_can_never_light():
    parts = [led("GND", "/LED_K"), r("R1", "/LED_K", "/LED", "1k"), chip("U1", "PB1:bidirectional=/LED"), C1]
    report = check_circuit(circuit(*parts))
    assert ("reversed-part", ("D1",)) in [(finding.rule, finding.references) for finding in report.findings]
    # With a negative supply in the design, a chip may pull it below ground.
    assert reviewed(parts).findings == []


def test_an_led_with_a_pin_that_is_connected_to_nothing():
    report = check_circuit(circuit(led("", "GND"), chip("U1", "PB1:bidirectional=/LED"), C1))
    assert not [said for said in report.not_checked if "failed" in said], report.not_checked


def test_an_led_current_that_depends_on_the_colour():
    def about(colour):
        return texts([led("Net-(D1-A)", "GND", value=colour), r("R1", "+3V3", "Net-(D1-A)", "10R")])

    assert "D1: with these resistors it depends on their forward voltage" in about("LED")
    assert reviewed([led("Net-(D1-A)", "GND", value="red"), r("R1", "+3V3", "Net-(D1-A)", "10R")]).findings


def test_usb_c_sockets():
    wrong = [usb("/CC1", "/CC2"), r("R1", "/CC1", "GND", "5.1k"), r("R2", "/CC2", "GND", "51k"), *SOCKET_LOAD]
    assert "R2 (51k) to GND, not 5.1k" in texts(wrong, "usb-c-cc")
    assert texts([usb("", ""), *SOCKET_LOAD], "usb-c-cc").startswith("warning")


def test_a_high_side_switch_needs_a_pull_up():
    driver = part("Q2", "B:input=/ON", "C=/GATE", "E=GND", lib_id="Transistor_BJT:X")
    parts = [fet("/GATE", "+5V"), driver, chip("U1", "OUT:output=/ON")]
    assert "error The gate of Q1 can only be pulled one way" in texts(parts, "mosfet-gate")
    assert "pull-up resistor from the gate of Q1 to +5V" in texts(parts, "mosfet-gate")
    assert reviewed([*parts, r("R1", "/GATE", "+5V")]).findings == []


def test_equal_channels_are_one_finding():
    pins = [f"P{n}:bidirectional=/EN{n}" for n in range(1, 9)]
    parts = [chip("U1", *pins), *(fet(f"/EN{n}", reference=f"Q{n}") for n in range(1, 9))]
    found = reviewed(parts).findings
    assert len(found) == 1 and len(found[0].references) == 9 and "The gates of Q1, Q2" in found[0].message


def test_parts_that_are_not_placed_count_for_nothing():
    parts = [bus("U1"), bus("U2"), *(r(f"R{n}", net, "+3V3", dnp=True) for n, net in ((1, "/SDA"), (2, "/SCL")))]
    assert [finding.rule for finding in reviewed(parts).findings] == ["i2c-pull-ups"]


def test_a_broken_rule_hides_nothing(monkeypatch):
    def broken(_):
        raise ZeroDivisionError

    monkeypatch.setattr(rules, "RULES", (("the moon", broken), *RULES))
    report = reviewed([bus("U1"), bus("U2")])
    assert [finding.rule for finding in report.findings] == ["i2c-pull-ups"]
    assert "The moon: this check failed with an error in KiAssist" in report.not_checked


def test_an_empty_design():
    report = check_circuit(circuit())
    assert not report.findings and not report.not_checked and "crystals" in report.checked[0]


@pytest.mark.kicad
def test_rules_on_a_schematic(tmp_path):
    shutil.copytree(REFERENCE, tmp_path / "kicad11")
    report = check_circuit(read_circuit(tmp_path / "kicad11" / "kicad11.kicad_sch"))
    assert [(finding.rule, finding.nets) for finding in report.findings] == [("missing-decoupling", ("+5V",))]
