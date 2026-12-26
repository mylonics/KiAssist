"""Blocks drawn by KiCad 11, and what makes a schematic hard to read."""

from __future__ import annotations

import re
import shutil
import time
from pathlib import Path
from typing import Any, List

import pytest

from kiassist_utils.kicad.drafts import drafts
from kiassist_utils.kicad.geometry import GRID
from kiassist_utils.kicad.legibility import check_legibility
from kiassist_utils.kicad.schematic_edits import EditError, SchematicEditor, pin_nets
from kiassist_utils.kicad.session import windowless

from .kicad_drawings import block, empty_schematic, libraries, net, opened, part, write_settings

pytestmark = pytest.mark.kicad

FIXTURE = Path(__file__).parent / "fixtures" / "kicad11"
SYMBOLS = ("Device", "power", "Amplifier_Operational", "Regulator_Linear", "MCU_ST_STM32G0", "Connector_Generic")
C, R = "Capacitor_SMD:C_0603_1608Metric", "Resistor_SMD:R_0603_1608Metric"

LDO = block(
    [part("u", "Regulator_Linear:AMS1117-3.3"), part("cin", "Device:C", "10uF", footprint=C),
     part("cout", "Device:C", "22uF", footprint=C)],
    net("u.VI", "cin.1", name="+5V"), net("u.VO", "cout.1", name="+3V3"), net("u.GND", "cin.2", "cout.2", name="GND"),
)
AMPLIFIER = block(
    [part("u", "Amplifier_Operational:MCP6001-OT"), part("rf", "Device:R", "100k"), part("rg", "Device:R", "10k")],
    net("u.+", name="IN"), net("u.1", "rf.1", name="OUT"), net("u.-", "rf.2", "rg.1"),
    net("rg.2", "u.V-", name="GND"), net("u.V+", name="+3V3"),
)
CONTROLLER = block(
    [part("u", "MCU_ST_STM32G0:STM32G031K8Tx"), *(part(f"c{n}", "Device:C", "100nF") for n in range(4))],
    net("u.VDD", *(f"c{n}.1" for n in range(4)), name="+3V3"),
    net("u.VSS", *(f"c{n}.2" for n in range(4)), name="GND"), net("u.PB6", name="SCL"), net("u.PB7", name="SDA"),
)


@pytest.fixture(scope="session")
def _kicad_settings(tmp_path_factory):
    return write_settings(
        tmp_path_factory.mktemp("kicad-settings"), SYMBOLS, ("Resistor_SMD", "Capacitor_SMD", "Package_TO_SOT_SMD"),
    )


@pytest.fixture
def empty(tmp_path) -> Path:
    return empty_schematic(tmp_path / "empty")


class TestAddBlock:
    def test_nets_are_as_asked(self, empty):
        draft = drafts.make(str(empty), [LDO])
        with opened(draft) as schematic:
            nets = {pin: name for pin, name in pin_nets(schematic).items() if not pin[0].startswith("#")}
            assert not check_legibility(schematic)
        assert nets == {
            ("U1", "3"): "+5V", ("C1", "1"): "+5V", ("U1", "2"): "+3V3", ("C2", "1"): "+3V3",
            ("U1", "1"): "GND", ("C1", "2"): "GND", ("C2", "2"): "GND",
        }
        assert draft.sentences == ["Add U1, C1 (10uF), C2 (22uF), connected as a block"]

    def test_a_block_that_is_cut_in_two_can_have_loose_parts(self, empty):
        loose = [part(f"r{n}", "Device:R", "10k") for n in range(60)]
        with opened(drafts.make(str(empty), [block([*LDO["parts"], *loose], *LDO["connections"])])) as schematic:
            assert len([symbol for symbol in schematic.get_symbols() if symbol.reference.startswith("R")]) == 60
            assert pin_nets(schematic)["C2", "1"] == "+3V3"

    def test_several_blocks_find_their_own_place(self, empty):
        with opened(drafts.make(str(empty), [LDO, AMPLIFIER, CONTROLLER])) as schematic:
            assert not check_legibility(schematic)
            for symbol in schematic.get_symbols():
                assert symbol.position.x % GRID == symbol.position.y % GRID == 0
            nets = pin_nets(schematic)
        # A net without a name is wired, and is not joined to anything else.
        feedback = nets["U2", "4"]
        assert {pin for pin, name in nets.items() if name == feedback} == {("U2", "4"), ("R1", "2"), ("R2", "1")}

    def test_later_changes_can_use_its_parts(self, empty):
        draft = drafts.make(str(empty), [
            CONTROLLER, {"action": "edit_symbol", "reference": "c0", "value": "4.7uF"},
            {"action": "add_no_connect", "pins": ["u.PA0"]},
        ])
        with opened(draft) as schematic:
            assert [s.value for s in schematic.get_symbols() if s.reference == "C1"] == ["4.7uF"]

    def test_place_near_a_part_and_at_a_position(self, empty):
        light = block(
            [part("r", "Device:R", "1k"), part("d", "Device:LED")],
            net("r.1", name="+3V3"), net("r.2", "d.A"), net("d.K", name="GND"),
        )
        with opened(drafts.make(str(empty), [{**LDO, "x": 150, "y": 100}, {**light, "near": "U1"}])) as schematic:
            places = {s.reference: s.position for s in schematic.get_symbols()}
            assert not check_legibility(schematic)
        assert all(places[name].x >= 149e6 and places[name].y >= 99e6 for name in ("U1", "C1", "C2"))
        assert abs(places["R1"].x - places["U1"].x) < 60e6 and abs(places["R1"].y - places["U1"].y) < 60e6

    def test_pins_of_parts_that_are_there(self, empty):
        pull_up = block([part("r", "Device:R", "10k")], net("r.1", name="+3V3"), net("r.2", "U1.PA0", name="BUTTON"))
        with opened(drafts.make(str(empty), [CONTROLLER, pull_up])) as schematic:
            nets = pin_nets(schematic)
        assert nets["R1", "2"].endswith("BUTTON") and nets["R1", "2"] == nets["U1", "7"]

    def test_second_unit_is_drawn_when_it_is_used(self, empty):
        dual = block(
            [part("u", "Amplifier_Operational:LM358"), part("c", "Device:C", "100nF")],
            net("u.1", "u.2", name="OUT"), net("u.3", name="IN"), net("u.8", "c.1", name="+5V"),
            net("u.4", "c.2", name="GND"),
        )
        with opened(drafts.make(str(empty), [dual])) as schematic:
            assert sorted(s.unit for s in schematic.get_symbols() if s.reference == "U1") == [1, 3]
            assert not check_legibility(schematic)

    @pytest.mark.parametrize("circuit", [
        block(
            [part("j", "Connector_Generic:Conn_01x03"), part("c", "Device:C", "100nF"), part("r", "Device:R", "1k"),
             part("d", "Device:LED"), part("pull", "Device:R", "10k")],
            net("j.1", "c.1", "r.1", "pull.1", name="+5V"), net("j.2", "c.2", "d.K", name="GND"), net("r.2", "d.A"),
            net("j.3", "pull.2", name="ENABLE"),
        ),
        block(
            [part("u", "Amplifier_Operational:LM358"), part("r1", "Device:R", "100k"), part("r2", "Device:R", "10k"),
             part("r3", "Device:R", "1k"), part("j", "Connector_Generic:Conn_01x04")],
            net("j.1", "u.8", name="+5V"), net("j.2", "u.4", "r2.2", "u.5", name="GND"), net("j.3", "u.3", name="IN"),
            net("j.4", "r3.2", name="OUT"), net("u.2", "r1.2", "r2.1"), net("u.1", "r1.1", "r3.1"), net("u.6", "u.7"),
        ),
    ], ids=["power", "amplifier"])
    def test_supply_ground_and_signals_at_a_connector(self, empty, circuit):
        """Its pins are so close that their names need room next to each other."""
        with opened(drafts.make(str(empty), [circuit])) as schematic:
            assert [str(issue) for issue in check_legibility(schematic)] == []

    def test_power_flag_counts_as_connected(self, empty):
        """ERC wants a wire between PWR_FLAG and the symbol of its net."""
        draft = drafts.make(str(empty), [
            LDO, {"action": "add_symbol", "lib_id": "power:PWR_FLAG", "name": "flag", "x": 200, "y": 100},
            {"action": "connect", "pins": ["flag.1"], "net": "GND"},
            block([part("flag2", "power:PWR_FLAG")], net("flag2.1", name="+5V"), x=220, y=100),
        ])
        assert [str(issue) for issue in draft.new_issues] == []

    @pytest.mark.parametrize("change, message", [
        ({"parts": []}, "parts must be a list"),
        ({"parts": [{"name": "u"}]}, "Part 1: lib_id is missing"),
        ({"parts": [part("r", "Device:R", rotation=90)]}, "Leave rotation and mirror out for r"),
        ({"parts": [part("r", "Device:R"), part("r", "Device:C")]}, "Two parts have the name 'r'"),
        ({"parts": [part("r", "Device:Nothing")]}, "'Device:Nothing' was not found"),
        ({"connections": []}, "connections must be a list"),
        ({"connections": [net("u.VI", "x.1")]}, "no part 'x' in this block or in the design"),
        ({"connections": [net("u.9", name="GND")]}, "u has no pin '9'"),
        ({"connections": [net("u.VI", name="+5V"), net("u.VI", name="VIN")]},
         r"\+5V and VIN are connected to the same"),
    ])
    def test_model_is_told_what_is_wrong(self, empty, change, message):
        with pytest.raises(EditError, match=message):
            drafts.make(str(empty), [{**LDO, **change}])

    def test_place_that_is_taken(self, empty):
        draft = drafts.make(str(empty), [{**LDO, "x": 60, "y": 60}, {**AMPLIFIER, "x": 60, "y": 60}, {**CONTROLLER, "x": 200, "y": 60}])
        assert draft.sentences[0] == "Add U1, C1 (10uF), C2 (22uF), connected as a block"
        said = re.fullmatch(r"Add U2, .* as a block at ([\d.]+), ([\d.]+), because it has no room at 60, 60", draft.sentences[1])
        # It goes to the closest place, not to the first free one of the page.
        assert said and abs(float(said[1]) - 60) + abs(float(said[2]) - 60) < 80
        assert draft.sentences[2].endswith("because it has no room at 200, 60")  # it would run off the page
        with opened(draft) as schematic:
            assert not check_legibility(schematic)
            assert pin_nets(schematic)["C2", "1"] == "+3V3"

    def test_a_frame_around_the_place_is_not_in_the_way(self, empty):
        text = empty.read_text(encoding="utf-8").rstrip()
        frame = '(rectangle (start 40 40) (end 180 150) (stroke (width 0) (type dash)) (fill (type none)))'
        empty.write_text(f"{text[:-1]}{frame})", encoding="utf-8")
        assert drafts.make(str(empty), [{**LDO, "x": 60, "y": 70}]).sentences[0].endswith("connected as a block")

    def test_a_name_for_the_block_is_no_mistake(self, empty):
        draft = drafts.make(str(empty), [{**LDO, "name": "supply"}])
        assert draft.sentences == ["Add U1, C1 (10uF), C2 (22uF), connected as a block"]


def _found(path: Path, edits: List[dict], changed: Any = None) -> List[str]:
    """Draw *edits*, each in a run of its own, and return what is hard to read."""
    with windowless(path, libraries="symbol") as kicad:
        schematic = kicad.get_schematic()
        for edit in edits:
            SchematicEditor(kicad, schematic).run([edit])
        ids = changed and {
            item.id.value for item in schematic.get_items()
            if getattr(item, "reference", "") in changed or type(item).__name__ in changed
        }
        return [str(issue) for issue in check_legibility(schematic, ids)]


def _symbol(lib_id: str, x: float, y: float, **more: Any) -> dict:
    return {"action": "add_symbol", "lib_id": lib_id, "x": x, "y": y, **more}


def _label(text: str, x: float, y: float) -> dict:
    return {"action": "add_label", "text": text, "x": x, "y": y}


OPAMP = _symbol("Amplifier_Operational:MCP6001-OT", 101.6, 101.6)
RESISTOR = _symbol("Device:R", 101.6, 101.6, value="10k")


class TestCheck:
    @pytest.mark.parametrize("edits, message", [
        ([_label("FIRST_SIGNAL", 50.8, 50.8), _label("SECOND_SIGNAL", 55.88, 50.8)],
         "Texts overlap: the label FIRST_SIGNAL, the label SECOND_SIGNAL"),
        ([OPAMP, _label("SIGNAL", 99.06, 101.6)], "A text is on top of a symbol: the label SIGNAL, U1"),
        ([OPAMP, {**OPAMP, "x": 104.14}], "Symbols overlap: U1, U2"),
        ([_symbol("Device:R", 5.08, 101.6)], "This is outside of the page frame: R1"),
        ([OPAMP, {"action": "add_wire", "points": [[101.6, 80.01], [101.6, 120.65]]}],
         "A wire runs through a symbol: U1"),
        ([OPAMP, {"action": "add_wire", "points": ["U1.1", [106.68, 101.6]]}],
         "A wire runs along a pin into the symbol: U1 pin 1"),
        ([RESISTOR, {"action": "add_wire", "points": [[102.87, 101.6], [111.76, 101.6]]}],
         "A wire runs through a text: the reference of R1"),
        ([RESISTOR, {"action": "add_wire", "points": [[91.44, 97.79], [111.76, 97.79]]}],
         "A wire runs over a pin and connects to it without a dot: R1 pin 1"),
        ([{"action": "add_wire", "points": [[50.8, 60.96], [101.6, 60.96]]},
          *({"action": "add_wire", "points": [[60.96 + 5.08 * n, 50.8], [60.96 + 5.08 * n, 71.12]]} for n in range(4))],
         "A wire crosses 4 others. Labels on its ends would be clearer"),
    ])
    def test_problem_is_found(self, empty, edits, message):
        assert message in _found(empty, edits)

    def test_kicad_does_connect_a_wire_that_runs_over_a_pin(self, empty):
        with windowless(empty, libraries="symbol") as kicad:
            schematic = kicad.get_schematic()
            SchematicEditor(kicad, schematic).run([
                RESISTOR, _symbol("Device:R", 88.9, 101.6),
                {"action": "add_wire", "points": ["R2.1", [111.76, 97.79]]},
            ])
            nets = pin_nets(schematic)
            assert not schematic.get_junctions()
        assert nets["R1", "1"] == nets["R2", "1"]

    def test_only_what_changed(self, empty):
        edits = [OPAMP, {**OPAMP, "x": 104.14}, _symbol("Device:R", 5.08, 101.6)]
        assert len(_found(empty, edits)) > 1
        shutil.rmtree(empty.parent)
        assert _found(empty_schematic(empty.parent), edits, {"R1"}) == [
            message for message in _found(empty_schematic(empty.parent / "again"), edits) if "R1" in message
        ]

    def test_added_parts_move_their_texts_out_of_the_way(self, empty):
        row = [_symbol("Device:R", 101.6 + 5.08 * n, 101.6, value="10k") for n in range(3)]
        assert not _found(empty, row)

    def test_quiet_on_the_drawings_that_come_with_kicad(self, tmp_path):
        found, slowest = [], 0.0
        for name in ("Arduino_Mega", "RaspberryPi-HAT", "BeagleBone-Black-Cape"):
            folder = tmp_path / name
            source = next((libraries() / "template").rglob(f"{name}.kicad_sch"), None)
            if source is None:
                pytest.skip("KiCad's templates are not installed")
            shutil.copytree(source.parent, folder)
            with windowless(folder / source.name) as kicad:
                schematic = kicad.get_schematic()
                start = time.perf_counter()
                found += check_legibility(schematic)
                slowest = max(slowest, time.perf_counter() - start)
        assert not found
        assert slowest < 1

    def test_reference_project(self, tmp_path):
        shutil.copytree(FIXTURE, tmp_path / "kicad11")
        with windowless(tmp_path / "kicad11" / "kicad11.kicad_sch") as kicad:
            [issue] = check_legibility(kicad.get_schematic())
        assert str(issue) == "Texts overlap: the +5V symbol, the GND symbol" and issue.severity == "warning"
