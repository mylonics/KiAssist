"""Tests for the requirements that are checked on every draft."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from kiassist_utils.kicad.circuit import read_circuit
from kiassist_utils.kicad.requirements_check import KINDS, Requirement, Requirements, check_requirements
from kiassist_utils.kicad.session import KiCadError

from .circuit_builder import chip, circuit, part

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"

BOARD = circuit(
    chip("U1", "SDA:bidirectional=/Sensor/SDA", "~{RESET}:input=/NRST", "BOOT0:input=", value="STM32G031K8Tx",
         fields={"MPN": "STM32G031K8T6"}),
    chip("U2", "SDA:bidirectional=/Sensor/SDA", value="BME280", fields={"MPN": "~"}),
    part("U3", "VI:power_in=+5V", "GND:power_in=GND", "VO:power_out=+3V3", value="LM7805", in_bom=False),
    part("C1", "+3V3", "GND", value="10uF 16V", footprint="Capacitor_SMD:C_0805_2012Metric", fields={"MPN": "CL21"}),
    part("C2", "+3V3", "GND", value="4u7", footprint="Capacitor_SMD:C_0603_1608Metric", fields={"MPN": "CL10"}),
    part("C3", "+3V3", "GND", value="100uF 6.3V", dnp=True),
    part("C4", "+5V", "GND", value="22uF 6.3V", footprint="Capacitor_SMD:C_0805_2012Metric", fields={"MPN": "CL21A"}),
    part("C5", "+5V", "GND", value="bulk", fields={"MPN": "X", "Voltage": "25"}),
    *(part(name, "/Sensor/SDA", "+3V3", value="10k", footprint="Resistor_SMD:R_0402_1005Metric",
           fields={"MPN": "RC0402"}) for name in ("R1", "R2")),
    part("R3", "/OUT", "/MID", value="1k", fields={"MPN": "R1K"}),
    part("R4", "/MID", "/IN", value="2.2k", fields={"MPN": "R2K2"}),
    part("FB1", "+5V", "/VMOTOR", fields={"MPN": "BLM18"}),
    part("J1", "/VMOTOR", "GND", lib_id="Connector:Conn_01x02", fields={"MPN": "B2B"}),
)


def check(kind: str, **more) -> str:
    """Return ``"met: ..."``, ``"broken: ..."`` or ``"not checked: ..."`` with the text."""
    report = check_requirements(BOARD, [Requirement("As agreed", kind, **more)])
    found = [f"broken: {f.message} {' '.join(f.evidence)} {f.fix}" for f in report.findings]
    found += [f"met: {text}" for text in report.checked] + [f"not checked: {text}" for text in report.not_checked]
    assert len(found) == 1
    return found[0]


@pytest.mark.parametrize("wanted, start, text", [
    (dict(kind="min_capacitance", net="+3V3", value="10uF"), "met", "+3V3 has 14.7µF"),
    (dict(kind="min_capacitance", net="+3V3", value="100 µF"), "broken", "at least 100µF together"),
    (dict(kind="max_capacitance", net="+3V3", value="10u"), "broken", "at most 10µF"),
    (dict(kind="max_capacitance", net="+3V3", value="0.1mF"), "met", "14.7µF"),
    (dict(kind="min_capacitance", net="+5V", value="22uF"), "met", "22µF"),  # C5 can only add to it
    (dict(kind="min_capacitance", net="+5V", value="47uF"), "not checked", "the value of C5"),
    (dict(kind="max_capacitance", net="+5V", value="47uF"), "not checked", "the value of C5"),
    (dict(kind="min_capacitance", net="/NRST", value="100nF"), "broken", "Add capacitors on /NRST"),
    (dict(kind="max_resistance", net="SDA", value="10k"), "met", "5kΩ from /Sensor/SDA to a supply"),
    (dict(kind="min_resistance", net="SDA", value="10k"), "broken", "Change R1 and R2"),
    (dict(kind="max_resistance", net="/OUT", other_net="/IN", value="3k3"), "met", "3.2kΩ"),
    (dict(kind="max_resistance", net="/NRST", value="10k"), "broken",
     "Add a resistor of at most 10kΩ from /NRST to a supply"),
    (dict(kind="min_resistance", net="/NRST", value="10k"), "not checked", "there is no resistor"),
    (dict(kind="part_present", part="bme280"), "met", "U2 (BME280)"),
    (dict(kind="part_present", part="STM32G031"), "met", "U1"),
    (dict(kind="part_present", part="7805"), "met", "U3"),
    (dict(kind="part_present", part="BME680"), "broken", "The closest are BME280"),
    (dict(kind="part_present", part="100uF"), "broken", "Clear “do not populate” of C3"),
    (dict(kind="part_present", part="fuse"), "broken", "there is no fuse"),
    (dict(kind="part_absent", part="10kOhm"), "broken", "Remove R1 and R2"),
    (dict(kind="part_absent", part="10uH"), "met", "no 10uH"),  # C1 is 10 µF, which is another part
    (dict(kind="part_absent", part="U9"), "met", "no U9"),
    (dict(kind="net_on_pin", net="SDA", part="U2", pin="SDA"), "met", "U2.3 (SDA) is on /Sensor/SDA"),
    (dict(kind="net_on_pin", net="+3V3", part="STM32G031", pin="BOOT0"), "broken", "U1.5 (BOOT0) is on no net"),
    (dict(kind="net_on_pin", net="+5V", part="J1", pin="1"), "met", "J1.1 is on +5V"),  # through the ferrite
    (dict(kind="net_not_on_pin", net="+5V", part="J1", pin="1"), "broken", "Disconnect J1.1 from +5V"),
    (dict(kind="net_not_on_pin", net="+5V", part="U1", pin="RESET"), "met", "U1.4 (RESET) is not on +5V"),
    (dict(kind="net_on_pin", net="+5V", part="U1", pin="REST"), "not checked",
     "U1 has no pin REST. The closest are RESET"),
    (dict(kind="net_on_pin", net="+5V", part="U7", pin="1"), "not checked", "there is no part U7"),
    (dict(kind="capacitor_rating", net="+5V", value="10V"), "broken", "C4 (22uF 6.3V) is made for 6.3V"),
    (dict(kind="capacitor_rating", net="+5V", value="6V3"), "met", "C4 and C5"),
    (dict(kind="capacitor_rating", net="+3V3", value="10"), "not checked", "C2 on +3V3 has no rating"),
    (dict(kind="bom_field"), "broken", "1 of 12 parts has no MPN"),  # neither U3 nor C3 is in it
    (dict(kind="bom_field", field="Value"), "broken", "FB1"),
    (dict(kind="package_sizes", packages=("0603", "0805"), part="capacitors"), "not checked", "C5 has no footprint"),
    (dict(kind="package_sizes", packages=("0402", "0603")), "broken", "C1 (10uF 16V) has the size 0805"),
], ids=lambda value: "-".join(map(str, value.values())) if isinstance(value, dict) else None)


def test_requirements(wanted, start, text):
    found = check(**wanted)
    assert found.startswith(f"{start}: ") and text in found and "As agreed" in found


def test_every_kind_is_tested_and_needs_what_it_says():
    marks = next(mark for mark in test_requirements.pytestmark if mark.name == "parametrize")
    assert {case[0]["kind"] for case in marks.args[1]} == set(KINDS)
    for kind, (needs, _) in KINDS.items():
        problem = Requirement("As agreed", kind).problem()
        assert all(name in problem for name in needs) and bool(problem) == bool(needs)


def test_a_net_that_does_not_exist():
    text = check("min_capacitance", net="+3V8", value="1uF")
    assert "no net +3V8 in this schematic. The closest are +3V3. The supplies are +3V3 and +5V" in text
    twice = circuit(part("R1", "/A/EN", "GND"), part("R2", "/B/EN", "GND"))
    report = check_requirements(twice, [Requirement("Slow start", "min_capacitance", net="EN", value="1uF")])
    assert "several nets are called EN: /A/EN and /B/EN" in report.not_checked[0]


@pytest.mark.parametrize("more, text", [
    (dict(kind="min_capacity"), "Did you mean min_capacitance?"),
    (dict(kind="colour"), "Use one of: min_capacitance,"),
    (dict(kind="min_capacitance", net="+5V", value="100"), "“100” is not a capacitance KiAssist can read"),
    (dict(kind="min_capacitance", net="+5V", value="10k"), "Write it like 100uF"),
    (dict(kind="max_resistance", net="+5V", value="10uF"), "is not a resistance"),
    (dict(kind="capacitor_rating", net="+5V", value="lots"), "is not a voltage"),
    (dict(kind="package_sizes", packages=("0402", "0604")), "0604 is not a chip size"),
    (dict(kind="bom_field", text=" "), "has no text"),
])


def test_what_makes_no_sense_is_refused(tmp_path, more, text):
    requirement = Requirement.from_dict({"text": "As agreed", **more})
    with pytest.raises(KiCadError) as error:
        Requirements(tmp_path).add(requirement)
    assert text in str(error.value)
    assert not (tmp_path / ".kiassist").exists()
    # A file may hold it all the same, and then it is not lost in silence.
    assert text in check_requirements(BOARD, [requirement]).not_checked[0]


def test_findings_name_the_requirement():
    first = Requirement("At least 100 µF on 3.3 V", "min_capacitance", net="+3V3", value="100uF")
    second = Requirement("At least 47 µF on 3.3 V", "min_capacitance", net="+3V3", value="47uF")
    report = check_requirements(BOARD, [first, second])
    assert len(report.sorted_findings()) == 2  # not one for both
    finding = report.findings[0]
    assert finding.source == "requirements" and finding.severity == "error" and finding.nets == ("+3V3",)
    assert finding.message == "The requirement “At least 100 µF on 3.3 V” is not met: +3V3 has 14.7µF."


def test_requirements_are_kept_with_the_project(tmp_path):
    kept = Requirements(tmp_path)
    assert kept.load() == []
    bulk = kept.add(Requirement("Bulk on 3.3 V", "min_capacitance", net="+3V3", value="100uF"))
    small = kept.add(Requirement.from_dict({"text": "Small parts", "kind": "package_sizes", "packages": "0402, 0603"}))
    assert small.packages == ("0402", "0603")
    worded = kept.add(Requirement("At least 100 µF on 3.3 V", "min_capacitance", net="+3V3", value="100uF"))
    assert worded.id == bulk.id and Requirements(tmp_path).load() == [small, worded]
    file = tmp_path / ".kiassist" / "requirements_checks.json"
    assert json.loads(file.read_text(encoding="utf-8"))["requirements"][0] == {
        "text": "Small parts", "kind": "package_sizes", "packages": ["0402", "0603"]}
    assert kept.remove(small.id) == small and kept.load() == [worded]
    with pytest.raises(KiCadError, match=f"{worded.id}: At least 100 µF"):
        kept.remove("nothing")


@pytest.mark.parametrize("text", ["not json", "[]", '{"requirements": 3}', '{"requirements": ["a"]}'])
def test_an_unreadable_file_is_not_written_over(tmp_path, text):
    file = tmp_path / ".kiassist" / "requirements_checks.json"
    file.parent.mkdir()
    file.write_text(text)
    with pytest.raises(KiCadError, match="could not be read"):
        Requirements(tmp_path).add(Requirement("All parts can be ordered", "bom_field"))
    assert file.read_text() == text


@pytest.mark.kicad
def test_requirements_on_a_schematic(tmp_path):
    shutil.copytree(REFERENCE, tmp_path / "kicad11")
    report = check_requirements(read_circuit(tmp_path / "kicad11" / "kicad11.kicad_sch"), [
        Requirement("R1 is 10k", "part_present", part="10k"),
        Requirement("Bulk on 5 V", "min_capacitance", net="+5V", value="100uF"),
    ])
    assert len(report.checked) == 1 and "+5V has no capacitor to ground" in report.findings[0].message
