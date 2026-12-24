"""Tests for the schematic reader."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from kiassist_utils.kicad_parser.schematic import Schematic
from kiassist_utils.kicad_parser.sexpr import parse

FIXTURES = Path(__file__).parent / "fixtures"
FIXTURE_SCH = FIXTURES / "test_schematic.kicad_sch"
#: Written by KiCad 11, with KiCad's own answers next to it (make_kicad11.py).
KICAD11_SCH = FIXTURES / "kicad11" / "kicad11.kicad_sch"


class TestSchematicLoad:
    """Tests for Schematic.load()."""

    def test_load_fixture_file(self):
        """Loads the fixture file without raising."""
        sch = Schematic.load(FIXTURE_SCH)
        assert sch is not None

    def test_version_parsed(self):
        """File format version is parsed as an integer."""
        sch = Schematic.load(FIXTURE_SCH)
        assert sch.version == 20231120

    def test_generator_parsed(self):
        """Generator string is parsed."""
        sch = Schematic.load(FIXTURE_SCH)
        assert sch.generator == "eeschema"

    def test_uuid_parsed(self):
        """Schematic UUID is populated."""
        sch = Schematic.load(FIXTURE_SCH)
        assert sch.uuid.value == "00000000-0000-0000-0000-000000000001"

    def test_paper_parsed(self):
        """Paper size string is parsed."""
        sch = Schematic.load(FIXTURE_SCH)
        assert sch.paper == "A4"

    def test_lib_symbols_parsed(self):
        """Embedded library symbols are parsed."""
        sch = Schematic.load(FIXTURE_SCH)
        assert len(sch.lib_symbols) == 1
        assert sch.lib_symbols[0].name == "Device:R"

    def test_symbols_parsed(self):
        """Placed symbol instances are parsed."""
        sch = Schematic.load(FIXTURE_SCH)
        assert len(sch.symbols) == 2

    def test_symbol_reference_value(self):
        """Symbol reference and value properties are accessible."""
        sch = Schematic.load(FIXTURE_SCH)
        r1 = next(s for s in sch.symbols if s.reference == "R1")
        assert r1.value == "10k"
        assert r1.footprint == "Resistor_SMD:R_0402_1005Metric"

    def test_symbol_lib_id(self):
        """Symbol lib_id is parsed correctly."""
        sch = Schematic.load(FIXTURE_SCH)
        r1 = next(s for s in sch.symbols if s.reference == "R1")
        assert r1.lib_id == "Device:R"

    def test_symbol_position(self):
        """Symbol placement position is parsed."""
        sch = Schematic.load(FIXTURE_SCH)
        r1 = next(s for s in sch.symbols if s.reference == "R1")
        assert r1.position.x == pytest.approx(81.28)
        assert r1.position.y == pytest.approx(50.8)

    def test_wires_parsed(self):
        """Wire segments are parsed."""
        sch = Schematic.load(FIXTURE_SCH)
        assert len(sch.wires) == 2

    def test_wire_coordinates(self):
        """Wire endpoint coordinates are parsed correctly."""
        sch = Schematic.load(FIXTURE_SCH)
        w = sch.wires[0]
        assert len(w.pts) == 2
        pts = list(w.pts)
        assert pts[0].x == pytest.approx(78.74)
        assert pts[0].y == pytest.approx(50.8)

    def test_junction_parsed(self):
        """Junction markers are parsed."""
        sch = Schematic.load(FIXTURE_SCH)
        assert len(sch.junctions) == 1
        assert sch.junctions[0].position.x == pytest.approx(81.28)

    def test_no_connect_parsed(self):
        """No-connect markers are parsed."""
        sch = Schematic.load(FIXTURE_SCH)
        assert len(sch.no_connects) == 1
        assert sch.no_connects[0].position.x == pytest.approx(86.36)

    def test_label_parsed(self):
        """Net labels are parsed."""
        sch = Schematic.load(FIXTURE_SCH)
        assert len(sch.labels) == 1
        assert sch.labels[0].text == "VCC"

    def test_global_label_parsed(self):
        """Global labels are parsed."""
        sch = Schematic.load(FIXTURE_SCH)
        assert len(sch.global_labels) == 1
        assert sch.global_labels[0].text == "GND"
        assert sch.global_labels[0].shape == "power_in"

    def test_nonexistent_file_raises(self):
        """Loading a nonexistent file raises FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            Schematic.load("/nonexistent/path/schematic.kicad_sch")

    def test_invalid_content_raises(self):
        """Loading invalid content raises ValueError."""
        with tempfile.NamedTemporaryFile(suffix=".kicad_sch", mode="w", delete=False) as f:
            f.write("(not_a_schematic (version 1))")
            name = f.name
        with pytest.raises(ValueError):
            Schematic.load(name)


class TestSchematicFindSymbols:
    """Tests for Schematic.find_symbols()."""

    def test_find_by_reference(self):
        """find_symbols(reference=…) returns the matching symbol."""
        sch = Schematic.load(FIXTURE_SCH)
        result = sch.find_symbols(reference="R1")
        assert len(result) == 1
        assert result[0].reference == "R1"

    def test_find_by_value(self):
        """find_symbols(value=…) returns all matching symbols."""
        sch = Schematic.load(FIXTURE_SCH)
        result = sch.find_symbols(value="10k")
        assert len(result) == 2

    def test_find_by_lib_id(self):
        """find_symbols(lib_id=…) filters by library identifier."""
        sch = Schematic.load(FIXTURE_SCH)
        result = sch.find_symbols(lib_id="Device:R")
        assert len(result) == 2

    def test_find_combined_filters(self):
        """Multiple filter arguments are ANDed together."""
        sch = Schematic.load(FIXTURE_SCH)
        result = sch.find_symbols(reference="R2", value="10k")
        assert len(result) == 1
        assert result[0].reference == "R2"

    def test_find_returns_empty_for_no_match(self):
        """No match returns an empty list."""
        sch = Schematic.load(FIXTURE_SCH)
        result = sch.find_symbols(reference="U99")
        assert result == []


class TestOtherItems:
    def test_title_block(self):
        block = Schematic.load(FIXTURE_SCH).title_block
        assert (block.title, block.date, block.revision, block.company) == (
            "Test Schematic", "2026-04-03", "1.0", "KiAssist",
        )
        assert block.comments == {1: "Top-level comment", 2: ""}

    def test_no_title_block(self):
        assert sheet().title_block is None

    def test_sheets(self):
        [sub] = Schematic.load(FIXTURE_SCH).sheets
        assert (sub.name, sub.file) == ("SubSheet", "sub.kicad_sch")
        assert [(pin.text, pin.shape) for pin in sub.pins] == [("CLK", "input")]

    def test_flags_of_a_part(self):
        [part] = sheet(
            '(symbol (lib_id "Device:R") (at 0 0 0) (exclude_from_sim yes) (in_bom no) (on_board no) (dnp yes))'
        ).symbols
        assert (part.exclude_from_sim, part.in_bom, part.on_board, part.dnp) == (True, False, False, True)

    def test_flags_that_are_missing(self):
        [part] = sheet('(symbol (lib_id "Device:R") (at 0 0 0))').symbols
        assert (part.exclude_from_sim, part.in_bom, part.on_board, part.dnp) == (False, True, True, False)

    def test_tilde_stands_for_no_value(self):
        [part] = sheet('(symbol (lib_id "Device:R") (at 0 0 0) (property "Value" "~" (at 0 0 0)))').symbols
        assert part.value == ""


class TestAgainstKiCad:
    """The reader must agree with KiCad about its own file."""

    @pytest.fixture
    def answers(self):
        return json.loads(KICAD11_SCH.with_suffix(".json").read_text())["pins"]

    @pytest.fixture
    def schematic(self):
        return Schematic.load(KICAD11_SCH)

    def test_file_format(self, schematic):
        assert schematic.version == 20261130

    def test_pins(self, schematic, answers):
        """Covers rotated and mirrored parts, and a part with three units."""
        ours = {
            f"{part.reference}/{pin.number}": [round(pin.position.x, 4), round(pin.position.y, 4), pin.name]
            for part in schematic.symbols for pin in schematic.pins_of(part)
        }
        assert ours == {key: answer[:3] for key, answer in answers.items()}

    def test_nets(self, schematic, answers):
        named = {}
        for key, (_x, _y, _name, net) in answers.items():
            if net and not net.startswith(("Net-(", "unconnected-(")) and not key.startswith("#"):
                named.setdefault(net.lstrip("/"), set()).add(key.replace("/", ":"))
        found = {net: set(pins) for net, pins in schematic.get_connected_nets().items()}
        assert found == named


PIN = """(lib_symbols (symbol "L:{name}" {power} (symbol "{name}_1_1"
    (pin {type} line (at 0 0 0) (length 0) (name "{pin}") (number "1") {hide}))))"""


def library(name="X", type="passive", pin="A", power=False, hidden=False):
    return PIN.format(
        name=name, type=type, pin=pin, power="(power)" if power else "", hide="(hide yes)" if hidden else "",
    )


def part(reference, x, y, name="X", value="v"):
    return (
        f'(symbol (lib_id "L:{name}") (at {x} {y} 0) (unit 1)'
        f' (property "Reference" "{reference}" (at 0 0 0)) (property "Value" "{value}" (at 0 0 0)))'
    )


def wire(*points):
    return "(wire (pts " + " ".join(f"(xy {x} {y})" for x, y in points) + "))"


def label(text, x, y, kind="label"):
    return f'({kind} "{text}" (at {x} {y} 0))'


def sheet(*items):
    return Schematic.from_tree(parse(f'(kicad_sch (version 20261130) {" ".join(items)})'))


class TestNets:
    def nets(self, *items):
        return sheet(*items).get_connected_nets()

    def test_label_at_a_wire_end(self):
        assert self.nets(library(), part("R1", 10, 0), wire((0, 0), (10, 0)), label("SIG", 0, 0)) == {"SIG": ["R1:1"]}

    def test_label_in_the_middle_of_a_wire(self):
        assert self.nets(library(), part("R1", 10, 0), wire((0, 0), (10, 0)), label("SIG", 5, 0)) == {"SIG": ["R1:1"]}

    def test_label_without_a_wire(self):
        assert self.nets(label("SIG", 0, 0)) == {"SIG": []}

    def test_crossing_wires_do_not_join(self):
        items = [library(), part("R1", 10, 0), part("R2", 5, 5), wire((0, 0), (10, 0)), wire((5, -5), (5, 5)), label("SIG", 0, 0)]
        assert self.nets(*items) == {"SIG": ["R1:1"]}
        assert self.nets(*items, "(junction (at 5 0))") == {"SIG": ["R1:1", "R2:1"]}

    def test_same_name_in_two_places(self):
        assert self.nets(library(), part("R1", 0, 0), part("R2", 50, 0), label("SIG", 0, 0), label("SIG", 50, 0)) == {
            "SIG": ["R1:1", "R2:1"]
        }

    def test_power_symbol_names_the_net(self):
        power = library("GND", "power_in", "", power=True)
        other = library().removeprefix("(lib_symbols ").removesuffix(")")
        joined = power.removesuffix(")") + other + ")"
        assert self.nets(joined, part("#PWR1", 0, 0, "GND", "GND"), part("R1", 0, 0)) == {"GND": ["R1:1"]}

    def test_power_flag_names_nothing(self):
        """PWR_FLAG is a power symbol too.  Naming its net would join every supply that has one."""
        power = library("PWR_FLAG", "power_out", "", power=True)
        assert self.nets(power, part("#FLG1", 0, 0, "PWR_FLAG", "PWR_FLAG")) == {}

    def test_hidden_supply_pin_joins_the_net_of_its_name(self):
        assert self.nets(library(type="power_in", pin="VCC", hidden=True), part("U1", 0, 0), label("VCC", 9, 9)) == {
            "VCC": ["U1:1"]
        }
