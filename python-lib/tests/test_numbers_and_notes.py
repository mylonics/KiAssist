"""New references for parts, notes on a sheet and marks at pins that lead nowhere."""

from __future__ import annotations

import math
import re
import shutil
from pathlib import Path

import pytest

from kiassist_utils.kicad.circuit import look_at, read_circuit
from kiassist_utils.kicad.drafts import _with_new_names, drafts
from kiassist_utils.kicad.rules import check_circuit
from kiassist_utils.kicad.schematic_edits import EditError
from kiassist_utils.kicad_parser.pcb import PCBBoard
from kiassist_utils.kicad_parser.schematic import Schematic

from .kicad_drawings import empty_schematic, write_settings

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"


def test_a_net_that_kicad_named_after_a_part():
    before = {("R2", "1"): "Net-(R1-Pad1)", ("R3", "1"): "Net-(R1-Pad1)", ("R2", "2"): "/OUT", ("R3", "2"): "Net-(R3-Pad2)"}
    after = {("R2", "1"): "Net-(R2-Pad1)", ("R3", "1"): "Net-(R2-Pad1)", ("R2", "2"): "/IN", ("R3", "2"): "GND"}
    # The same pins are on it.  A net with a name of its own was renamed, which is news.
    assert _with_new_names(before, after) == {**before, ("R2", "1"): "Net-(R2-Pad1)", ("R3", "1"): "Net-(R2-Pad1)", ("R3", "2"): "GND"}


@pytest.fixture
def schematic(tmp_path, monkeypatch):
    """Four resistors in two rows, with a net without a name between those of the first."""
    home = tmp_path / "settings"
    home.mkdir()
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(write_settings(home, ("Device", "power"), ("Resistor_SMD",))))
    path = empty_schematic(tmp_path / "empty")
    places = {"R7": (100, 100), "R2": (150, 100), "R9": (100, 150), "R4": (150, 150)}
    drafts.place(drafts.make(str(path), [
        *({"action": "add_symbol", "lib_id": "Device:R", "reference": name, "x": x, "y": y, "value": name[1:] + "k"} for name, (x, y) in places.items()),
        {"action": "connect", "pins": ["R7.2", "R2.2"]}, {"action": "connect", "pins": ["R7.1"], "net": "IN"},
        {"action": "connect", "pins": ["R2.1", "R9.1"], "net": "GND"},
    ]).id)
    return path


def _joined(circuit):
    """Return which pins are connected, by the values of their parts, which stay."""
    return sorted(sorted((circuit.parts[pin.part].value, pin.number) for pin in pins) for pins in circuit.nets.values())


def _values(path):
    return {name: part.value for name, part in read_circuit(str(path)).parts.items()}


@pytest.mark.kicad
class TestNumbers:
    @pytest.mark.parametrize("how, wanted", [
        ({}, {"R1": "7k", "R2": "2k", "R3": "9k", "R4": "4k"}),
        ({"by": "columns"}, {"R1": "7k", "R2": "9k", "R3": "2k", "R4": "4k"}),
        ({"by": "number", "start": 10}, {"R10": "2k", "R11": "4k", "R12": "7k", "R13": "9k"}),
        ({"references": ["R7", "R9"]}, {"R1": "7k", "R2": "2k", "R3": "9k", "R4": "4k"}),  # not those of the others
    ])
    def test_from_draft_to_undo(self, schematic, how, wanted):
        was, before = schematic.read_bytes(), read_circuit(str(schematic))
        draft = drafts.make(str(schematic), [{"action": "renumber", **how}], [])
        assert draft.nets == {} and draft.new_issues == [] and not draft.needs_a_look, draft.to_dict()
        drafts.place(draft.id)
        assert _values(schematic) == wanted
        now = read_circuit(str(schematic))
        assert _joined(now) == _joined(before)
        drafts.undo(draft.id)
        assert schematic.read_bytes() == was

    def test_the_sentence_names_all_parts(self, schematic):
        draft = drafts.make(str(schematic), [{"action": "renumber", "prefix": "R"}], [])
        assert draft.sentences == ["Renumber 2 parts: R7 is R1, R9 is R3"]

    def test_one_part_with_all_its_nets(self, schematic):
        """It said that every net of the part would change, when nets was given."""
        draft = drafts.make(str(schematic), [{"action": "edit_symbol", "reference": "R7", "new_reference": "R70", "value": "1k"}], [])
        assert draft.nets == {} and not draft.needs_a_look
        drafts.place(draft.id)
        assert _values(schematic) == {"R70": "1k", "R2": "2k", "R9": "9k", "R4": "4k"}

    def test_two_parts_change_places(self, schematic):
        rename = {"action": "edit_symbol", "nets": None}
        draft = drafts.make(str(schematic), [
            {**rename, "reference": old, "new_reference": new} for old, new in (("R7", "R99"), ("R2", "R7"), ("R99", "R2"))
        ], [])
        assert draft.renamed == {"R7": "R2", "R2": "R7"} and draft.nets == {}

    def test_changes_after_it_use_the_new_numbers(self, schematic):
        draft = drafts.make(str(schematic), [
            {"action": "add_symbol", "lib_id": "Device:R", "name": "new", "near": "R4", "value": "5k"},
            {"action": "renumber", "by": "number"}, {"action": "connect", "pins": ["new.1", "R3.1"], "net": "OUT"},
        ], ["OUT"])
        drafts.place(draft.id)
        found = read_circuit(str(schematic))
        assert sorted(found.parts[pin.part].value for pin in found.nets["/OUT"]) == ["4k", "5k"]  # R4 is R3 now

    @pytest.mark.parametrize("how, message", [
        ({"by": "size"}, "by must be"), ({"start": "1"}, "whole number"), ({"prefix": "Q"}, "no such parts"),
        ({"references": ["R1"]}, "There is no part 'R1'"), ({"references": ["R2"], "start": 2}, "have those references already"),
    ])
    def test_model_is_told_what_is_wrong(self, schematic, how, message):
        with pytest.raises(EditError, match=message):
            drafts.make(str(schematic), [{"action": "renumber", **how}])


def _call_it(path, new, *references):
    """Give parts another reference without KiAssist, as when they were just drawn or copied."""
    text = path.read_text(encoding="utf-8")
    for reference in references:
        text = text.replace(f'"{reference}"', f'"{new}"')
    path.write_text(text, encoding="utf-8")


@pytest.mark.kicad
class TestPartsWithoutTheirOwnNumber:
    """KiAssist gave all three the reference "R?1", and called the draft clean."""

    @pytest.fixture
    def drawn(self, schematic):
        _call_it(schematic, "R?", "R7", "R9", "R4")
        return schematic

    def test_from_draft_to_undo(self, schematic, drawn):
        was = drawn.read_bytes()
        draft = drafts.make(str(drawn), [{"action": "renumber", "by": "missing"}], [])
        assert draft.sentences == ["Give a number to 3 parts: R1 (7k), R3 (9k), R4 (4k)"]
        assert draft.nets == {} and draft.new_issues == [] and not draft.needs_a_look, draft.to_dict()
        drafts.place(draft.id)
        assert _values(drawn) == {"R1": "7k", "R2": "2k", "R3": "9k", "R4": "4k"}
        assert [["2k", "1"], ["9k", "1"]] in [[list(pin) for pin in pins] for pins in _joined(read_circuit(str(drawn)))]
        drafts.undo(draft.id)
        assert drawn.read_bytes() == was
        # They come after those that have one.
        both = drafts.make(str(drawn), [{"action": "renumber", "by": "number"}], [])
        assert both.sentences == ["Renumber 1 part: R2 is R1; give a number to 3 parts: R2 (7k), R3 (9k), R4 (4k)"]

    def test_another_change_in_the_draft_is_not_hidden(self, drawn):
        wires = [wire.uuid.value for wire in Schematic.load(drawn).wires]
        changes = [{"action": "remove", "ids": wires}, {"action": "renumber", "by": "missing"}]
        with pytest.raises(EditError, match="would also change pins on nets"):
            drafts.make(str(drawn), changes, [])
        assert {part for part, _ in drafts.make(str(drawn), changes).nets} & {"R1", "R3", "R4"}

    def test_one_that_is_there_twice(self, schematic):
        _call_it(schematic, "R2", "R9")
        draft = drafts.make(str(schematic), [{"action": "renumber", "by": "missing"}], [])
        assert draft.sentences == ["Give a number to 1 part: R1 (9k)"] and draft.nets == {}
        drafts.place(draft.id)
        assert _values(schematic) == {"R1": "9k", "R2": "2k", "R4": "4k", "R7": "7k"}
        with pytest.raises(EditError, match="have a number of their own"):
            drafts.make(str(schematic), [{"action": "renumber", "by": "missing"}])

    def test_units_that_belong_together(self, tmp_path, monkeypatch):
        home = tmp_path / "settings"
        home.mkdir()
        monkeypatch.setenv("KICAD_CONFIG_HOME", str(write_settings(home, ("Amplifier_Operational", "power"), ())))
        path = empty_schematic(tmp_path / "empty")
        drafts.place(drafts.make(str(path), [
            {"action": "add_symbol", "lib_id": "Amplifier_Operational:LM358", "reference": name, "unit": unit, "x": 60 + 50 * unit, "y": y}
            for name, y in (("U1", 60), ("U2", 120)) for unit in (1, 2)
        ]).id)
        _call_it(path, "U?", "U1", "U2")
        drafts.place(drafts.make(str(path), [{"action": "renumber"}], []).id)
        parts = read_circuit(str(path)).parts
        assert {name: sorted(place.unit for place in part.places) for name, part in parts.items()} == {"U1": [1, 2], "U2": [1, 2]}

    @pytest.mark.parametrize("change", [
        {"action": "edit_symbol", "reference": "R?", "value": "1k"}, {"action": "connect", "pins": ["R?.1"], "net": "OUT"},
        {"action": "remove", "references": ["R?"]}, {"action": "move_symbol", "reference": "R?", "rotation": 90},
    ])
    def test_nobody_knows_which_one_is_meant(self, drawn, change):
        with pytest.raises(EditError, match='3 parts have the reference R\\?.*"by": "missing"'):
            drafts.make(str(drawn), [change])

    def test_whoever_reads_it_is_told(self, drawn):
        _, circuit, note = look_at(str(drawn))
        assert "R? (3 parts)" in note and circuit.parts["R2"].shared_by == 1
        [finding] = check_circuit(circuit).findings
        assert finding.rule == "same-reference" and finding.severity == "error"


@pytest.mark.kicad
class TestNotes:
    def test_from_draft_to_undo(self, schematic):
        was = schematic.read_bytes()
        draft = drafts.make(str(schematic), [
            {"action": "add_text", "text": "Gain = 11,\nset by R2", "near": "R2"}, {"action": "add_text", "text": "Prototype", "size": 5},
            {"action": "add_text", "text": "Here", "x": 200, "y": 50},
        ], [])
        assert draft.hard_to_read == [] and not draft.needs_a_look
        assert draft.sentences[0] == "Write \u201cGain = 11, set by R2\u201d near R2" and draft.sentences[2].endswith("at 199.39, 49.53")
        drafts.place(draft.id)
        assert '(text "Gain = 11,\\nset by R2"' in schematic.read_text(encoding="utf-8")
        drafts.undo(draft.id)
        assert schematic.read_bytes() == was

    def test_beside_the_unit_that_somebody_means(self, tmp_path):
        shutil.copytree(REFERENCE, tmp_path / "kicad11")
        path = tmp_path / "kicad11" / "kicad11.kicad_sch"
        units = sorted((symbol for symbol in Schematic.load(path).symbols if symbol.reference == "U1"), key=lambda symbol: symbol.unit)
        last = units[-1]
        drafts.place(drafts.make(str(path), [
            {"action": "add_text", "text": "Gain", "near": "U1"}, {"action": "add_text", "text": "Supply", "near": f"U1{chr(64 + last.unit)}"},
        ], []).id)
        for text, wanted in (("Gain", units[0]), ("Supply", last)):
            at = re.search(rf'\(text "{text}".*?\(at ([\d.]+) ([\d.]+)', path.read_text(encoding="utf-8"), re.DOTALL)
            here = float(at[1]), float(at[2])
            assert min(units, key=lambda unit: math.dist(here, (unit.position.x, unit.position.y))) is wanted
        with pytest.raises(EditError, match="There is no part 'U1Z'"):
            drafts.make(str(path), [{"action": "add_text", "text": "a", "near": "U1Z"}])

    @pytest.mark.parametrize("how, message", [
        ({"text": " "}, "text is empty"), ({"text": "a", "x": 5}, "Give x and y"), ({"text": "a", "size": 200}, "height of the letters"),
    ])
    def test_model_is_told_what_is_wrong(self, schematic, how, message):
        with pytest.raises(EditError, match=message):
            drafts.make(str(schematic), [{"action": "add_text", **how}])


@pytest.mark.kicad
class TestOpenPins:
    def test_all_of_a_part(self, schematic):
        draft = drafts.make(str(schematic), [{"action": "add_no_connect", "pins": ["R9", "R4"]}], [])
        assert draft.sentences == ["Mark R9.2, R4.1, R4.2 as not connected"]
        drafts.place(draft.id)
        with pytest.raises(EditError, match="R4 has no open pins"):
            drafts.make(str(schematic), [{"action": "add_no_connect", "pins": ["R4"]}])

    def test_not_those_that_need_a_net(self, tmp_path, monkeypatch):
        """It marked the supply of an amplifier too, and ERC had nothing left to say."""
        home = tmp_path / "settings"
        home.mkdir()
        monkeypatch.setenv("KICAD_CONFIG_HOME", str(write_settings(home, ("Amplifier_Operational", "power"), ())))
        path = str(empty_schematic(tmp_path / "empty"))
        drafts.place(drafts.make(path, [
            {"action": "add_symbol", "lib_id": "Amplifier_Operational:LM358", "reference": "U1", "unit": unit} for unit in (1, 2, 3)
        ]).id)
        draft = drafts.make(path, [{"action": "add_no_connect", "pins": ["U1"]}], [])
        assert draft.sentences == ["Mark U1.1, U1.7 as not connected"] and draft.needs_a_look
        assert draft.notes[0].startswith("U1.2 (-), U1.3 (+), U1.4 (V-), U1.5 (+), U1.6 (-), U1.8 (V+) are supply pins or inputs, open and not marked.")
        drafts.place(draft.id)
        with pytest.raises(EditError, match=r"U1\.8 \(V\+\) are supply pins or inputs"):
            drafts.make(path, [{"action": "add_no_connect", "pins": ["U1"]}])
        assert drafts.make(path, [{"action": "add_no_connect", "pins": ["U1.5"]}], []).sentences == ["Mark U1.5 as not connected"]

    def test_a_block_at_a_marked_pin(self, schematic):
        """KiCad kept the mark, and ERC complained about it in the next draft."""
        drafts.place(drafts.make(str(schematic), [{"action": "add_no_connect", "pins": ["R4"]}], []).id)
        draft = drafts.make(str(schematic), [{
            "action": "add_block", "parts": [{"name": "r", "lib_id": "Device:R", "value": "1k"}],
            "connections": [{"net": "OUT", "pins": ["r.1", "R4.1"]}, {"net": "GND", "pins": ["r.2"]}],
        }], ["OUT", "GND"])
        assert not [issue for issue in draft.new_issues if "no-connect" in str(issue).lower() or "no connect" in str(issue).lower()]


@pytest.mark.kicad
def test_a_long_value_stays_on_the_page(schematic):
    """Beside a part at the right edge there is no room for it."""
    draft = drafts.make(str(schematic), [
        {"action": "add_symbol", "lib_id": "Device:R", "x": 283, "y": 100, "value": "a value that is far too long for here"},
    ], [])
    assert not [issue for issue in draft.hard_to_read if "outside" in issue.message]


@pytest.mark.kicad
def test_the_board_gets_the_new_numbers(tmp_path):
    """The parts are the same, so nothing is new: no net, no missing connection, no finding."""
    shutil.copytree(REFERENCE, tmp_path / "kicad11")
    schematic, board = (tmp_path / "kicad11" / f"kicad11.kicad_{kind}" for kind in ("sch", "pcb"))
    # Its only track joins two nets, and KiCad gives it the net of one or the other.
    drafts.place(drafts.make(str(board), [{"action": "remove", "tracks_of": ["Net-(R1-Pad1)"]}]).id)
    drafts.place(drafts.make(str(schematic), [{"action": "renumber", "prefix": "R", "start": 101, "by": "number"}], []).id)
    before = {part.reference: (part.position.x, part.position.y) for part in PCBBoard.load(board).footprints}

    draft = drafts.make(str(board), [{"action": "update_from_schematic"}], [])
    names = [name for name in sorted(before) if name.startswith("R")]
    assert draft.sentences == ["Rename " + ", ".join(f"{name} to R{100 + int(name[1:])}" for name in names)]
    assert not draft.nets and not draft.new_issues and not draft.fixed_issues, draft.to_dict()
    drafts.place(draft.id)
    after = {part.reference: (part.position.x, part.position.y) for part in PCBBoard.load(board).footprints}
    assert after == {f"R{100 + int(name[1:])}" if name in names else name: place for name, place in before.items()}


@pytest.mark.kicad
def test_the_board_gets_a_new_part_whatever_nets_are_named(tmp_path):
    """What an update connects is in the schematic already, so the model does not have to say it."""
    shutil.copytree(REFERENCE, tmp_path / "kicad11")
    schematic, board = (str(tmp_path / "kicad11" / f"kicad11.kicad_{kind}") for kind in ("sch", "pcb"))
    drafts.place(drafts.make(schematic, [
        {"action": "add_symbol", "lib_id": "Device:C", "name": "c", "near": "U1", "value": "100nF", "footprint": "Capacitor_SMD:C_0603_1608Metric"},
        {"action": "connect", "pins": ["c.1"], "net": "+5V"}, {"action": "connect", "pins": ["c.2"], "net": "GND"},
    ], ["+5V", "GND"]).id)
    assert drafts.make(board, [{"action": "update_from_schematic"}], []).sentences[0] == "Add C1 from the schematic"


@pytest.mark.kicad
def test_pins_of_the_unit_that_was_added(tmp_path, monkeypatch):
    """Both amplifiers of an LM358 have a pin called "-"."""
    home = tmp_path / "settings"
    home.mkdir()
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(write_settings(home, ("Amplifier_Operational", "power"), ())))
    path = str(empty_schematic(tmp_path / "empty"))
    lm358 = {"action": "add_symbol", "lib_id": "Amplifier_Operational:LM358", "reference": "U1"}
    draft = drafts.make(path, [
        {**lm358, "name": "one"}, {**lm358, "unit": 2, "name": "other"},
        {"action": "connect", "pins": ["other.-", "other.7"]}, {"action": "connect", "pins": ["one.+", "other.+"], "net": "GND"},
        {"action": "connect", "pins": ["one.-"], "net": "IN"},
    ])
    assert {pin for pin, (_, net) in draft.nets.items() if net == "GND"} == {("U1", "3"), ("U1", "5")}
    assert draft.nets["U1", "6"] == draft.nets["U1", "7"]
    with pytest.raises(EditError, match="U1 has several pins named -"):
        drafts.make(path, [{**lm358}, {**lm358, "unit": 2}, {"action": "connect", "pins": ["U1.-"], "net": "GND"}])


@pytest.mark.kicad
def test_an_output_leads_back_to_its_input_around_the_symbol(tmp_path, monkeypatch):
    home = tmp_path / "settings"
    home.mkdir()
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(write_settings(home, ("Amplifier_Operational", "power"), ())))
    lm358 = {"action": "add_symbol", "lib_id": "Amplifier_Operational:LM358", "reference": "U1"}
    draft = drafts.make(str(empty_schematic(tmp_path / "empty")), [
        {**lm358, "name": "one"}, {**lm358, "unit": 2, "name": "other"},
        # The way of the second one is beside that of the first.
        {"action": "connect", "pins": ["one.-", "one.1"]}, {"action": "connect", "pins": ["other.-", "other.7"]},
    ])
    assert draft.hard_to_read == []
    assert draft.nets["U1", "1"] == draft.nets["U1", "2"] != draft.nets["U1", "6"] == draft.nets["U1", "7"]


@pytest.mark.kicad
def test_a_label_runs_beside_a_part_that_is_in_its_way(schematic):
    draft = drafts.make(str(schematic), [
        # Its lower pin points at R4.
        {"action": "add_symbol", "lib_id": "Device:C", "name": "c", "x": 150, "y": 140, "value": "1uF"},
        {"action": "connect", "pins": ["c.2"], "net": "SENSOR"}, {"action": "connect", "pins": ["c.1"], "net": "GND"},
    ])
    assert draft.hard_to_read == [] and draft.nets["C1", "2"][1].endswith("SENSOR")


@pytest.mark.kicad
def test_a_name_where_every_wire_runs_through_a_part(schematic):
    wall = [{"action": "add_symbol", "lib_id": "Device:R", "x": 125, "y": 100 + 7.62 * step, "value": "1k"} for step in range(-5, 6)]
    drafts.place(drafts.make(str(schematic), wall).id)
    draft = drafts.make(str(schematic), [{"action": "connect", "pins": ["R9.2", "R4.2"]}])
    assert draft.hard_to_read == [] and draft.nets["R9", "2"][1] == draft.nets["R4", "2"][1]


@pytest.mark.kicad
def test_a_part_has_room_for_its_value(tmp_path, monkeypatch):
    home = tmp_path / "settings"
    home.mkdir()
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(write_settings(home, ("Amplifier_Operational", "Device", "power"), ())))
    path = str(empty_schematic(tmp_path / "empty"))
    resistors = [{"name": f"r{n}", "lib_id": "Device:R", "value": value} for n, value in enumerate(("100k", "10k", "1k"), 1)]
    drafts.place(drafts.make(path, [{
        "action": "add_block", "parts": [{"name": "u", "lib_id": "Amplifier_Operational:LM358"}, *resistors],
        "connections": [
            {"pins": ["u.1", "r1.1", "r3.1"]}, {"pins": ["u.2", "r1.2", "r2.1"]}, {"pins": ["u.3"], "net": "IN"},
            {"pins": ["r3.2"], "net": "OUT"}, {"pins": ["u.8"], "net": "+5V"}, {"pins": ["u.4", "r2.2"], "net": "GND"},
        ],
    }]).id)
    draft = drafts.make(path, [
        {"action": "add_symbol", "lib_id": "Device:C", "name": "c", "near": "U1", "value": "100nF"},
        {"action": "connect", "pins": ["c.1"], "net": "+5V"}, {"action": "connect", "pins": ["c.2"], "net": "GND"},
    ])
    assert draft.hard_to_read == []
