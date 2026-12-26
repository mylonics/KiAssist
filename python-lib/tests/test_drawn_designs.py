"""Edits on designs in the state that people have theirs in.

Supplies with a name of their own, nets that nobody named, sheets where a net
is called something else or that are used twice, and findings from before.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

import pytest

from kiassist_utils.kicad.checks import Issue, cancel_out, split_usual
from kiassist_utils.kicad.circuit import Circuit, read_circuit
from kiassist_utils.kicad.drafts import Draft, _not_announced, drafts
from kiassist_utils.kicad.symbol_items import EditError

from .kicad_drawings import block, empty_schematic, net, part, write_settings

R, C = "Resistor_SMD:R_0603_1608Metric", "Capacitor_SMD:C_0603_1608Metric"
OFF_GRID, SINGLE_LABEL, PIN_TO_PIN = 2, 28, 54


def _issue(kind: int, message: str, *items: str, severity: str = "warning", ids: Sequence[str] = ()) -> Issue:
    return Issue(severity, message, items, tuple(ids), 0, 0, "/", (kind, frozenset(ids or items)))


# ------------------------------------------------------------- without KiCad


class TestFindings:
    def test_a_label_that_is_drawn_again_is_the_same_finding(self):
        old = [_issue(SINGLE_LABEL, "Label connected to only one pin", "label SDA", ids=["1"])]
        new = [_issue(SINGLE_LABEL, "Label connected to only one pin", f"label {name}", ids=[name]) for name in ("SDA", "SDA", "SCL")]
        added, fixed = cancel_out(new, old)
        assert [issue.items for issue in added] == [("label SDA",), ("label SCL",)] and not fixed

    def test_a_part_with_another_number_is_the_same_part(self):
        old, new = [_issue(3, "Pin not connected", "R1 pin 2")], [_issue(3, "Pin not connected", "R501 pin 2")]
        assert cancel_out(new, old) == (new, old)
        assert cancel_out(new, old, {"R1": "R501"}) == ([], [])

    def test_the_place_in_a_message_does_not_matter(self):
        old, new = ([_issue(43, f"Label connects more than one wire at {x}, 990600", "label A", ids=[str(x)])] for x in (195, 200))
        assert cancel_out(new, old) == ([], [])

    def test_what_a_design_is_full_of(self):
        grid, types = "Symbol pin or wire end off connection grid", "Pins of type Unspecified and Passive are connected"
        before = [_issue(OFF_GRID, grid, "wire"), _issue(PIN_TO_PIN, types, "U1 pin 1", "R1 pin 1")]
        usual = [_issue(OFF_GRID, grid, "R9"), _issue(PIN_TO_PIN, types, "U1 pin 2", "R9 pin 1")]
        assert split_usual(usual, before) == ([], usual)
        assert split_usual(usual, []) == (usual, [])

    @pytest.mark.parametrize("finding", [
        _issue(3, "Pin not connected", "R9 pin 1", severity="error"),
        _issue(SINGLE_LABEL, "Label connected to only one pin", "label X"),
        _issue(PIN_TO_PIN, "Pins of type Output and Bidirectional are connected", "U1 pin 1", "U2 pin 1"),
        _issue(OFF_GRID, "Symbol pin or wire end off connection grid", "wire", severity="error"),
    ])
    def test_what_is_about_the_circuit_is_always_worth_a_look(self, finding):
        assert split_usual([finding], [finding]) == ([finding], [])


@pytest.mark.parametrize("before, after, nets, uses, surprises", [
    # A net that is on another sheet now.
    ("/out", "/Filter/out", [], {}, 0),
    ("/out", "/Filter/in", [], {}, 2),
    # The same drawing is used for R2 and R3 too.
    ("Net-(R1-Pad1)", "", ["Net-(R1-Pad1)"], {}, 0),
    ("Net-(R1-Pad1)", "", [], {}, 2),
])
def test_nets_nobody_has_to_announce(before, after, nets, uses, surprises):
    pins = [("R1", "1"), ("U1", "1")]
    assert len(_not_announced(dict.fromkeys(pins, before), dict.fromkeys(pins, after), nets, uses)) == surprises


def test_one_use_of_a_sheet_stands_for_all():
    before = {("R1", "1"): "/A/IN", ("R2", "1"): "Net-(R2-Pad1)", ("R3", "1"): "Net-(R3-Pad1)"}
    after = dict.fromkeys(before, "")
    uses = {"R1": {"R2"}, "R2": {"R1"}}
    assert _not_announced(before, after, ["IN"], uses) == ["R3.1 from Net-(R3-Pad1) to not connected"]


# ------------------------------------------------------------------ in KiCad


@pytest.fixture(scope="session")
def _kicad_settings(tmp_path_factory):
    return write_settings(
        tmp_path_factory.mktemp("kicad-settings"),
        ("Device", "power", "Amplifier_Operational", "Regulator_Linear", "Sensor_Temperature", "Connector_Generic"),
        ("Resistor_SMD", "Capacitor_SMD"),
    )


class _Design:
    def __init__(self, folder: Path) -> None:
        self.path = str(empty_schematic(folder / "design"))

    def draw(self, *changes: Dict[str, Any]) -> Circuit:
        drafts.place(drafts.make(self.path, list(changes)).id)
        return read_circuit(self.path)

    def change(self, *changes: Dict[str, Any], nets: Sequence[str] = None) -> Tuple[Draft, Circuit]:
        draft = drafts.make(self.path, list(changes), nets)
        drafts.place(draft.id)
        return draft, read_circuit(self.path)

    def edit_file(self, name: str, *pairs: Tuple[str, str]) -> None:
        file = Path(self.path).with_name(name)
        text = file.read_text(encoding="utf-8")
        for old, new in pairs:
            text, count = re.subn(old, new, text)
            assert count
        file.write_text(text, encoding="utf-8")


@pytest.fixture
def design(tmp_path):
    return _Design(tmp_path)


def _connections(circuit: Circuit) -> set:
    return {frozenset(pin.id for pin in pins) for pins in circuit.nets.values() if len(pins) > 1}


def _on(circuit: Circuit, name: str) -> set:
    return {pin.id for pin in circuit.nets.get(name, ()) if not pin.id.startswith("#")}


def _new_problems(draft: Draft) -> List[str]:
    return [str(issue) for issue in draft.new_issues if "configuration does not include" not in issue.message]


SENSOR = block(
    [part("U1", "Sensor_Temperature:LM75B"), part("R1", "Device:R", "4.7k", footprint=R), part("R2", "Device:R", "4.7k", footprint=R),
     part("C1", "Device:C", "100nF", footprint=C), part("J1", "Connector_Generic:Conn_01x04", "SENSOR")],
    net("J1.1", "U1.8", "R1.1", "R2.1", "C1.1", name="+5V"), net("J1.2", "U1.4", "U1.5", "U1.6", "U1.7", "C1.2", name="GND"),
    net("J1.3", "U1.1", "R1.2", name="SDA"), net("J1.4", "U1.2", "R2.2", name="SCL"),
)
#: Nets without names.
AMPLIFIER = block(
    [part("U1", "Amplifier_Operational:LM358"), part("R1", "Device:R", "100k"), part("R2", "Device:R", "10k"),
     part("R3", "Device:R", "1k"), part("J1", "Connector_Generic:Conn_01x04")],
    net("J1.1", "U1.8", name="+5V"), net("J1.2", "U1.4", "R2.2", "U1.5", name="GND"), net("J1.3", "U1.3", name="IN"),
    net("U1.2", "R1.2", "R2.1"), net("U1.1", "R1.1", "R3.1"), net("U1.6", "U1.7"), net("R3.2", "J1.4"),
)
CAP = {"action": "add_symbol", "lib_id": "Device:C", "name": "cap", "near": "U1", "value": "1uF", "footprint": C}


@pytest.mark.kicad
class TestSuppliesWithTheirOwnName:
    """The usual way to name a supply that KiCad has no symbol for: another value for one that it has."""

    @pytest.fixture
    def sensor(self, design):
        design.draw(SENSOR)
        design.edit_file("empty.kicad_sch", (r'\(property "Value" "\+5V"(?=[^"]*?\(at [^"]*?\(effects)', '(property "Value" "VBUS_5V"'))
        assert _on(read_circuit(design.path), "VBUS_5V") == {"J1.1", "U1.8", "R1.1", "R2.1", "C1.1"}
        return design

    def test_a_new_part_gets_that_supply(self, sensor):
        draft, after = sensor.change(
            CAP, {"action": "connect", "pins": ["cap.1"], "net": "VBUS_5V"}, {"action": "connect", "pins": ["cap.2"], "net": "GND"},
            nets=["VBUS_5V", "GND"],
        )
        assert "C2.1" in _on(after, "VBUS_5V") and "+5V" not in after.nets
        # Nothing drove it before either, at whichever of its symbols KiCad says so.
        assert not _new_problems(draft) and not draft.reasons_to_look()

    def test_so_does_a_block(self, sensor):
        _, after = sensor.change(
            block([part("r", "Device:R", "1k"), part("d", "Device:LED")], net("r.1", name="VBUS_5V"), net("r.2", "d.A"), net("d.K", name="GND")),
            nets=["VBUS_5V", "GND"],
        )
        assert "R3.1" in _on(after, "VBUS_5V") and "+5V" not in after.nets

    def test_a_part_keeps_it_when_it_moves_or_is_replaced(self, sensor):
        before = read_circuit(sensor.path)
        _, after = sensor.change(
            {"action": "move_symbol", "reference": "C1", "rotation": 90}, {"action": "replace_symbol", "reference": "R1", "lib_id": "Device:R_US"},
            nets=[],
        )
        assert _connections(after) == _connections(before)


@pytest.mark.kicad
class TestNetsWithoutAName:
    def test_a_part_joins_the_net(self, design):
        before = design.draw(AMPLIFIER)
        name = before.parts["R3"].pin("2").net
        assert name.startswith("Net-(")
        _, after = design.change(CAP, {"action": "connect", "pins": ["cap.1"], "net": name}, {"action": "connect", "pins": ["cap.2"], "net": "GND"},
                                 nets=[name, "GND"])
        assert {"C1.1", "R3.2", "J1.4"} in _connections(after)
        assert f"/{name}" not in after.nets  # as the text of a label

    def test_also_when_the_pin_that_gave_the_name_is_taken_off(self, design):
        before = design.draw(AMPLIFIER)
        name = before.parts["U1"].pin("1").net
        _, after = design.change(
            {"action": "disconnect", "pins": ["U1.1"]},
            {"action": "add_symbol", "lib_id": "Device:R", "name": "r", "near": "U1", "value": "33"},
            {"action": "connect", "pins": ["r.1", "U1.1"]}, {"action": "connect", "pins": ["r.2"], "net": name}, nets=[name],
        )
        assert {frozenset({"R4.1", "U1.1"}), frozenset({"R4.2", "R1.1", "R3.1"})} <= _connections(after)

    def test_a_block_reaches_a_pin_by_its_name_alone(self, design):
        design.draw(AMPLIFIER)
        _, after = design.change(
            block([part("r", "Device:R", "10k"), part("c", "Device:C", "1nF")], net("U1.1", "r.1"), net("r.2", "c.1"), net("c.2", name="GND")),
        )
        assert _on(after, "/U1A_1") or {"R4.1", "U1.1", "R1.1", "R3.1"} in _connections(after)

    def test_a_name_that_there_is_not(self, design):
        design.draw(AMPLIFIER)
        with pytest.raises(EditError, match=r"There is no net 'Net-\(U9-FB\)'.*Connect to a pin of the net instead"):
            design.change({"action": "connect", "pins": ["J1.3"], "net": "Net-(U9-FB)"})


SHEET = [
    {"action": "add_sheet", "name": "Amp"},
    {"action": "add_symbol", "lib_id": "Device:R", "name": "a", "x": 60, "y": 60, "value": "10k", "sheet": "/Amp/"},
    {"action": "add_symbol", "lib_id": "Device:R", "name": "b", "x": 100, "y": 60, "value": "1k", "sheet": "/Amp/"},
    {"action": "add_label", "pin": "a.1", "text": "IN", "kind": "hierarchical", "shape": "input"},
    {"action": "add_label", "pin": "b.2", "text": "OUT", "kind": "hierarchical", "shape": "output"},
    {"action": "connect", "pins": ["a.2", "b.1"]},
    {"action": "add_sheet_pins", "sheet": "/Amp/"},
    {"action": "add_symbol", "lib_id": "Connector_Generic:Conn_01x03", "name": "j", "x": 60, "y": 60, "sheet": "/"},
    {"action": "connect", "pins": ["j.1", "Amp.OUT"], "net": "LEFT"},
    {"action": "connect", "pins": ["j.2", "Amp.IN"], "net": "MIC"},
]


@pytest.mark.kicad
class TestNetsWithAnotherNameOnASheet:
    def test_a_part_joins_by_the_name_that_leads_there(self, design):
        before = design.draw(*SHEET)
        assert _on(before, "/LEFT") == {"J1.1", "R2.2"}
        draft, after = design.change({**CAP, "near": "R2"}, {"action": "connect", "pins": ["cap.1"], "net": "/LEFT"},
                                     {"action": "connect", "pins": ["cap.2"], "net": "GND"}, nets=["/LEFT", "GND"])
        assert _on(after, "/LEFT") == {"J1.1", "R2.2", "C1.1"}

    def test_a_pin_comes_back_with_the_label_that_leads_out(self, design):
        before = design.draw(*SHEET)
        draft, after = design.change(
            {"action": "disconnect", "pins": ["R2.2"]}, {"action": "connect", "pins": ["R2.2"], "net": "/LEFT"}, nets=["/LEFT"],
        )
        assert _connections(after) == _connections(before) and not _new_problems(draft)

    def test_a_net_that_does_not_lead_there(self, design):
        design.draw(*SHEET, {"action": "connect", "pins": ["J1.3"], "net": "ELSE"})
        with pytest.raises(EditError, match="The net /ELSE does not lead to the sheet /Amp/"):
            design.change({"action": "connect", "pins": ["R2.1"], "net": "/ELSE"})

    def test_a_name_the_sheet_already_gives(self, design):
        # The wire on the first sheet has no label: the net has the name from the sheet below.
        design.draw(*SHEET[:-3], {"action": "add_symbol", "lib_id": "Device:R", "x": 220, "y": 60, "sheet": "/"})
        _, after = design.change({"action": "connect", "pins": ["R3.1"], "net": "/Amp/OUT"})
        assert {"R3.1", "R2.2"} in _connections(after)


@pytest.mark.kicad
class TestASheetUsedTwice:
    @pytest.fixture
    def stereo(self, design):
        design.draw(*SHEET)
        file = Path(design.path)
        text = file.read_text(encoding="utf-8")
        start = text.index("\n\t(sheet\n")
        end = text.index("\n\t)\n", start) + 3
        again = text[start:end].replace('"Amp"', '"Amp2"')
        again = re.sub(r'\(uuid "[0-9a-f]{8}', lambda found: found[0][:-8] + format(int(found[0][-8:], 16) ^ 0xFFFF, "08x"), again)
        again = re.sub(r"\(at ([\d.]+) ([\d.]+)", lambda found: f"(at {found[1]} {float(found[2]) + 63.5:g}", again)
        file.write_text(text[:end] + again + text[end:], encoding="utf-8")
        design.draw({"action": "renumber", "by": "missing"})
        circuit = read_circuit(design.path)
        assert {name: found.sheet for name, found in circuit.parts.items() if name[0] == "R"} == {
            "R1": "/Amp/", "R2": "/Amp/", "R3": "/Amp2/", "R4": "/Amp2/",
        }
        return design

    def test_a_pin_comes_off_in_both(self, stereo):
        draft, after = stereo.change(
            {"action": "disconnect", "pins": ["R1.2"]}, {"action": "add_no_connect", "pins": ["R1.2", "R2.1"]}, nets=["Net-(R1-Pad2)"],
        )
        assert "and with it R3 on /Amp2/, which is the same drawing" in draft.sentences[0]
        assert not after.parts["R1"].pin("2").net and not after.parts["R3"].pin("2").net

    def test_a_part_goes_from_both(self, stereo):
        draft, after = stereo.change({"action": "remove", "references": ["R2"]}, nets=["/LEFT", "Net-(R1-Pad2)"])
        assert set(after.parts) == {"R1", "R3", "J1"}
        assert draft.sentences == ["Remove R2, and with it R4 on /Amp2/, which is the same drawing"]

    def test_a_new_part_has_a_number_in_both(self, stereo):
        draft, after = stereo.change(
            {**CAP, "near": "R2"}, {"action": "connect", "pins": ["cap.1", "R2.1"]}, {"action": "connect", "pins": ["cap.2"], "net": "GND"},
        )
        assert {name: found.sheet for name, found in after.parts.items() if name[0] == "C"} == {"C1": "/Amp/", "C2": "/Amp2/"}
        assert _on(after, "GND") == {"C1.2", "C2.2"}
        assert [issue.message for issue in draft.new_issues] == ["Input Power pin not driven by any Output Power pins"]

    def test_a_replaced_part_keeps_both_numbers(self, stereo):
        before = read_circuit(stereo.path)
        _, after = stereo.change({"action": "replace_symbol", "reference": "R3", "lib_id": "Device:R_US"}, nets=[])
        assert _connections(after) == _connections(before)
        assert {after.parts[name].lib_id for name in ("R1", "R3")} == {"Device:R_US"}

    def test_the_user_is_told_that_both_change(self, stereo):
        draft, after = stereo.change({"action": "edit_symbol", "reference": "R1", "value": "22k"})
        assert draft.sentences == ["Set R1 value to 22k, and with it R3 on /Amp2/, which is the same drawing"]
        assert after.parts["R3"].value == "22k"

    def test_the_same_for_both_is_done_once(self, stereo):
        def across(name: str, resistor: str) -> List[Dict[str, Any]]:
            return [
                {**CAP, "name": name, "near": resistor}, {"action": "connect", "pins": [f"{name}.1", f"{resistor}.1"]},
                {"action": "connect", "pins": [f"{name}.2", f"{resistor}.2"]},
            ]

        draft, after = stereo.change(*across("a", "R1"), *across("b", "R3"))
        assert {name for name in after.parts if name[0] == "C"} == {"C1", "C2"}
        assert draft.sentences[3] == "C2 on /Amp2/ is there with C1 on the other sheet, as both are the same drawing"
        assert {frozenset({"R1.2", "R2.1", "C1.2"}), frozenset({"R3.2", "R4.1", "C2.2"})} <= _connections(after)
        # Two at the same place are two.
        _, after = stereo.change(*({**CAP, "name": name, "near": resistor} for name, resistor in (("a", "R1"), ("b", "R1"), ("c", "R3"), ("d", "R3"))))
        assert {name for name in after.parts if name[0] == "C"} == {f"C{number}" for number in range(1, 7)}

    def test_at_another_place_it_is_another_part(self, stereo):
        _, after = stereo.change({**CAP, "name": "a", "near": "R1"}, {**CAP, "name": "b", "near": "R4"})
        assert {name for name in after.parts if name[0] == "C"} == {"C1", "C2", "C3", "C4"}

    def test_a_block_for_both_is_one_too_many(self, stereo):
        def filters(*pins: str) -> List[Dict[str, Any]]:
            return [
                {**block([part("c", "Device:C"), part("r", "Device:R")], net("c.1", "r.1", name="GND"), net("c.2", "r.2", pin)), "sheet": sheet}
                for sheet, pin in zip(("/Amp/", "/Amp2/"), pins)
            ]

        with pytest.raises(EditError, match="/Amp/ and /Amp2/ are the same drawing, so this block is on /Amp2/ already"):
            stereo.change(*filters("R2.1", "R4.1"))
        _, after = stereo.change(*filters("R1.1", "R4.2"))  # at the input and at the output
        assert {name for name in after.parts if name[0] == "C"} == {"C1", "C2", "C3", "C4"}

    def test_parts_and_wires_go_once_when_both_are_named(self, stereo):
        draft, _ = stereo.change({"action": "disconnect", "pins": ["R1.2"]}, {"action": "disconnect", "pins": ["R3.2"]})
        assert not draft.notes
        draft, after = stereo.change({"action": "remove", "references": ["R2"]}, {"action": "remove", "references": ["R4"]})
        assert set(after.parts) == {"R1", "R3", "J1"}
        assert draft.sentences[1] == "R4 is gone with that, as both sheets are the same drawing"

    def test_its_parts_do_not_go_to_another_sheet(self, stereo):
        with pytest.raises(EditError, match="is used more than once, so these parts would be gone from its other uses"):
            stereo.change({"action": "add_sheet", "name": "Else"}, {"action": "move_to_sheet", "references": ["R1"], "sheet": "/Else/"})


@pytest.mark.kicad
class TestPlaces:
    def test_a_part_steps_aside_from_the_wires_of_others(self, design):
        before = design.draw(SENSOR, {"action": "add_symbol", "lib_id": "Device:R", "x": 200, "y": 150}, {"action": "connect", "pins": ["R3.1"], "net": "A"})
        place = before.parts["R1"].places[0]
        draft, after = design.change({"action": "move_symbol", "reference": "R3", "x": place.x, "y": place.y}, nets=[])
        assert _connections(after) == _connections(before)
        assert "as its pins would touch something at" in draft.sentences[0]

    def test_texts_do_not_stay_on_a_part_that_is_turned(self, design):
        design.draw(SENSOR)
        draft, _ = design.change({"action": "move_symbol", "reference": "C1", "rotation": 90}, nets=[])
        assert not [str(issue) for issue in draft.hard_to_read if "of C1" in str(issue)]


@pytest.mark.kicad
def test_nothing_to_mark_is_no_reason_to_refuse_the_rest(design):
    design.draw(SENSOR)
    draft, _ = design.change({"action": "add_no_connect", "pins": ["R1", "U1"]}, {"action": "edit_symbol", "reference": "R1", "value": "10k"})
    assert draft.sentences[0] == "Mark U1.3 as not connected; R1 has no open pins: all are connected or marked already"
    with pytest.raises(EditError, match="leave the design as it is. R1 has no open pins"):
        design.change({"action": "add_no_connect", "pins": ["R1"]})


@pytest.mark.kicad
def test_an_older_file_format_is_no_reason_to_look_again(design):
    design.draw(SENSOR)
    design.edit_file("empty.kicad_sch", (r"\(version \d+\)", "(version 20250114)"), (r'\(generator_version "[^"]*"\)', '(generator_version "9.0")'))
    draft = drafts.make(design.path, [{"action": "edit_symbol", "reference": "R1", "value": "10k"}], [])
    assert any("file format of KiCad 11" in warning for warning in draft.warnings())
    assert not draft.needs_a_look
