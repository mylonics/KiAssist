"""Circuit blocks: their calculations, their files, and the built-in ones drawn by KiCad."""

from __future__ import annotations

import copy
import json
import re
from collections import defaultdict
from typing import Any, Dict, List

import pytest

from kiassist_utils import blocks
from kiassist_utils.blocks import BlockError
from kiassist_utils.blocks.expressions import ExpressionError, evaluate, fill, rail
from kiassist_utils.config_store import kiassist_home
from kiassist_utils.importer.pin_pads import footprint_pad_numbers
from kiassist_utils.kicad.drafts import drafts
from kiassist_utils.kicad.legibility import check_legibility
from kiassist_utils.kicad.schematic_edits import pin_nets
from kiassist_utils.kicad.values import parse_value

from .kicad_drawings import empty_schematic, libraries, opened, write_settings

BUILT_IN = (
    "connector-esd", "crystal", "decoupling", "i2c-pull-ups", "ldo-adjustable", "ldo-fixed", "led-indicator",
    "rc-low-pass", "reset-button", "resistor-divider", "reverse-polarity", "usb-c-sink",
)


class TestExpressions:
    @pytest.mark.parametrize("text, result", [
        ("1 + 2 * 3", 7), ("2 ** 10", 1024), ("7 // 2", 3), ("-volts", -5), ("volts > 3 and volts < 6", True),
        ("'low' if volts < 3 else 'high'", "high"), ('{"red": 2.0, "blue": 3.0}[color]', 2.0), ("nothing or 4", 4),
        ("e12(1000)", 1000), ("e6(9.9e-9, 'down')", 6.8e-9),
        ("e24(1240)", 1200), ("e12(1250, 'up')", 1500), ("e96(358.3)", 357),
        ("rail(3.3)", "+3V3"), ("rail(12)", "+12V"), ("rail(-5)", "-5V"), ("pad(4, 2)", "04"),
        ("fixed(3.30001, 1)", "3.3"),
        ("count(names)", 2), ("item(names, 2)", "SCL"), ("min(3, 1, 2)", 1), ("round(2.567, 1)", 2.6),
    ])
    def test_result(self, text, result):
        assert evaluate(text, {"volts": 5, "color": "red", "nothing": None, "names": ("SDA", "SCL")}) == result

    @pytest.mark.parametrize("text", [
        "__import__('os').system('ls')", "volts.__class__", "(lambda: 1)()", "[n for n in names]", "open('/etc/hosts')",
        "names[0]", "f'{volts}'", "(volts := 3)", "'a' * 9", "10 ** 20 ** 20", "10.0 ** 20 * 10.0 ** 20", "1 / 0",
        "e12(-1)", "e12(volts, 'sideways')", "unknown", "volts +", "", "(" * 400, "1 + " * 200 + "1", "item(names, 3)",
        "volts < color", "rail(volts, key=1)",
    ])
    def test_what_is_refused(self, text):
        with pytest.raises(ExpressionError):
            evaluate(text, {"volts": 5, "color": "red", "names": ("SDA", "SCL")})

    def test_values_as_in_a_schematic_and_for_people(self):
        names = {"r": 4700, "small": 0.22, "c": 1e-6, "volts": 3.3, "count": 4}
        units = {"r": "Ω", "small": "Ω", "c": "F", "volts": "V"}
        assert fill("{r} {small} {c} {volts} {count}", names, units) == "4.7k 0.22 1uF 3.3V 4"
        assert fill("{r:Ω} {c:F} {volts * 2:V}", names, units) == "4.7kΩ 1µF 6.6V"

    def test_names_of_kicad_are_left_alone(self):
        assert fill("~{RESET} ${VALUE}", {}, {}) == "~{RESET} ${VALUE}"

    def test_name_of_a_rail(self):
        assert [rail(volts) for volts in (1.8, 5, 12.5, 48)] == ["+1V8", "+5V", "+12V5", "+48V"]


BLOCK: Dict[str, Any] = {
    "name": "my-divider", "title": "Divider", "description": "Halves a voltage.",
    "parameters": [
        {"name": "vin", "description": "Voltage at the input", "unit": "V", "example": "12V", "max": "24V"},
        {"name": "current", "description": "Current", "unit": "A", "default": "1mA"},
        {"name": "pairs", "description": "How many", "type": "integer", "default": 1, "min": 1, "max": 3},
        {"name": "size", "description": "Size", "choices": ["0402", "0603"], "default": "0603"},
        {"name": "filter", "description": "Capacitor", "unit": "F", "default": None},
        {"name": "lines", "description": "Nets", "type": "list", "default": ["A", "B"]},
        {"name": "fitted", "description": "Whether to fit it", "type": "flag", "default": True},
    ],
    "ports": [
        {"name": "IN", "description": "Input", "volts": "vin"}, {"name": "OUT", "description": "Output", "net": "HALF"},
        {"name": "GND", "description": "Ground", "net": "GND"},
        {"name": "EN", "description": "Enable", "optional": True},
    ],
    "calculation": [
        {"stop_if": "vin < 1", "message": "{vin:V} is too low."},
        {"name": "r", "formula": "e24(vin / 2 / current)", "unit": "Ω", "description": "resistors"},
    ],
    "changes": [
        {"action": "add_block", "parts": [
            {"name": "r1", "lib_id": "Device:R", "value": "{r}"}, {"name": "r2", "lib_id": "Device:R", "value": "{r}"},
            {"when": "filter", "items": [{"name": "c", "lib_id": "Device:C", "value": "{filter}"}]},
            {"repeat": "pairs", "items": [{"name": "x{i}", "lib_id": "Device:R", "value": "0"}]},
        ], "connections": [
            {"net": "{IN}", "pins": ["r1.1"]},
            {"net": "{OUT}", "pins": ["r1.2", "r2.1", {"when": "filter", "items": ["c.1"]}]},
            {"net": "{GND}", "pins": ["r2.2", {"when": "filter", "items": ["c.2"]}]},
        ]},
        {"when": "EN", "items": [{"action": "connect", "pins": ["x1.1"], "net": "{EN}"}]},
    ],
    "notes": ["Draws {vin / 2 / r:A}.", {"when": "size == '0402'", "items": ["Small parts."]}],
    "sources": [{"title": "A book", "page": 7}],
}


def _saved(**changes: Any) -> str:
    """Save a variant of BLOCK and return its name."""
    blocks.save_block({**copy.deepcopy(BLOCK), **changes}, overwrite=True)
    return BLOCK["name"]


class TestExpand:
    def test_changes_and_notes(self):
        changes, notes = blocks.expand(_saved(), {"vin": "12V"})
        [change] = changes
        parts = [(part["name"], part["value"]) for part in change["parts"]]
        assert parts == [("r1", "6.2k"), ("r2", "6.2k"), ("x1", "0")]
        assert change["connections"] == [
            {"net": "+12V", "pins": ["r1.1"]}, {"net": "HALF", "pins": ["r1.2", "r2.1"]},
            {"net": "GND", "pins": ["r2.2"]},
        ]
        assert notes == [
            "Assumed, because it was not given: current 1mA.", "Calculated: resistors 6.2kΩ.", "Draws 968µA.",
            "The numbers are from A book, page 7.",
        ]

    def test_groups_and_ports(self):
        changes, notes = blocks.expand(
            _saved(), {"vin": 10, "filter": "100nF", "pairs": "2", "size": "0402"}, {"IN": "VBAT", "EN": "ON"},
            near="U3",
        )
        block, connect = changes
        assert [part["name"] for part in block["parts"]] == ["r1", "r2", "c", "x1", "x2"]
        assert block["connections"][0] == {"net": "VBAT", "pins": ["r1.1"]}
        assert block["connections"][1]["pins"] == ["r1.2", "r2.1", "c.1"]
        assert connect == {"action": "connect", "pins": ["x1.1"], "net": "ON"}
        assert block["near"] == "U3" and "near" not in connect and "x" not in block
        assert "Small parts." in notes

    def test_place_is_given_on(self):
        [change], _ = blocks.expand(_saved(), {"vin": "12V"}, x=100, y=50.8, sheet="/Power/")
        assert (change["x"], change["y"], change["sheet"]) == (100, 50.8, "/Power/")

    def test_voltage_is_read_from_the_name_of_the_net(self):
        [change], notes = blocks.expand(_saved(), ports={"IN": "/+5V"})
        assert change["parts"][0]["value"] == "2.4k" and not any("vin" in note for note in notes)

    def test_nets_that_a_draft_may_change(self):
        changes = blocks.expand("ldo-fixed", ports={"VIN": "VBUS", "EN": "PWR_EN"})[0]
        changes.append({"action": "add_label", "text": "SENSE", "pin": "u.1"})
        changes.append({"action": "add_no_connect", "pins": ["u.4"]})
        assert sorted(blocks.nets_of(changes)) == ["+3V3", "GND", "PWR_EN", "SENSE", "VBUS"]

    def test_none_leaves_an_optional_value_out(self):
        names = [part["name"] for part in blocks.expand("decoupling", {"count": 2, "bulk": "none"})[0][0]["parts"]]
        assert names == ["c1", "c2"]

    def test_a_parameter_by_the_name_that_models_give_it(self):
        named = blocks.expand("decoupling", {"quantity": 2, "value": "1uF", "package": "0603"})[0]
        assert named == blocks.expand("decoupling", {"count": 2, "capacitance": "1uF", "size": "0603"})[0]
        with pytest.raises(BlockError, match="no parameter 'value'"):  # both are given, so it is something else
            blocks.expand("decoupling", {"value": "1uF", "capacitance": "100nF"})

    @pytest.mark.parametrize("parameters, ports, message", [
        ({}, {}, "vin is missing: Voltage at the input. For example '12V'"),
        ({"vin": "lots"}, {}, "vin must be a value such as '12V', not 'lots'"),
        ({"vin": "12A"}, {}, "vin is in V, but '12A' is in A"),
        ({"vin": "48V"}, {}, "vin must be at most 24V, not 48V"),
        ({"vin": 0.5}, {}, "500mV is too low"),
        ({"vin": "12V", "vout": 3}, {}, r"has no parameter 'vout'. Its parameters are vin \(12V\); current \(1mA\); pairs \(1\); size \(0402, 0603\); .*lines \(A, B\)"),
        ({"vin": "12V", "size": "1206"}, {}, "size must be one of 0402, 0603, not '1206'"),
        ({"vin": "12V", "pairs": 1.5}, {}, "pairs must be a whole number"),
        ({"vin": "12V", "pairs": 4}, {}, "pairs must be at least 1 and at most 3, not 4"),
        ({"vin": "12V", "lines": "A,A"}, {}, "lines lists A twice"),
        ({"vin": "12V", "lines": [1]}, {}, "lines must be a list of texts"),
        ({"vin": "12V", "fitted": "maybe"}, {}, "fitted must be true or false"),
        ({"vin": "12V"}, {"INPUT": "VBAT"}, "has no port 'INPUT'. Its ports are IN, OUT, GND, EN"),
        ({"vin": "12V"}, {"IN": "+5V"}, r"vin is 12V, but the net \+5V is 5V by its name"),
        ({"vin": "12V"}, {"OUT": "GND"}, "ports OUT and GND are both on GND"),
        ({"vin": "12V"}, {"OUT": 5}, "port OUT needs the name of a net"),
        ({"vin": "12V", "current": 0}, {}, "divides by zero"),
    ])
    def test_model_is_told_what_is_wrong(self, parameters, ports, message):
        with pytest.raises(BlockError, match=message):
            blocks.expand(_saved(), parameters, ports)


class TestFiles:
    def test_folders_and_which_one_counts(self, tmp_path):
        path = blocks.save_block(BLOCK)
        assert path == kiassist_home() / "blocks" / "my-divider.json"
        assert blocks.get("my-divider").origin == "user"

        project = blocks.save_block({**BLOCK, "title": "Of the project"}, tmp_path)
        assert project == tmp_path / ".kiassist" / "blocks" / "my-divider.json"
        found = {block.name: block for block in blocks.list_blocks(tmp_path)}
        assert (found["my-divider"].title, found["my-divider"].origin) == ("Of the project", "project")
        assert blocks.get("my-divider").title == "Divider"
        _, notes = blocks.expand("my-divider", {"vin": "12V"}, project_dir=tmp_path)
        assert notes[-1].startswith("This block is a file of the project")

    def test_written_block_can_be_saved_again(self, tmp_path):
        data = blocks.written("ldo-fixed")
        assert blocks.save_block({**data, "name": "my-ldo"}, tmp_path).is_file()
        assert blocks.expand("my-ldo", project_dir=tmp_path)[0] == blocks.expand("ldo-fixed")[0]

    def test_a_block_is_not_replaced_by_accident(self):
        blocks.save_block(BLOCK)
        with pytest.raises(BlockError, match="There is a block my-divider"):
            blocks.save_block(BLOCK)
        blocks.save_block({**BLOCK, "title": "Better"}, overwrite=True)
        assert blocks.get("my-divider").title == "Better"

    def test_broken_file_does_not_hide_the_others(self):
        folder = kiassist_home() / "blocks"
        folder.mkdir(parents=True)
        (folder / "broken.json").write_text("{", encoding="utf-8")
        assert {block.name for block in blocks.list_blocks()} == set(BUILT_IN)
        with pytest.raises(BlockError, match="broken.json cannot be used"):
            blocks.get("broken")

    @pytest.mark.parametrize("name", ["../../secret", "nothing", "", None])
    def test_unknown_block(self, name):
        with pytest.raises(BlockError, match="There is no block .* There are connector-esd, crystal"):
            blocks.get(name)

    def test_a_name_that_is_nearly_right(self):
        assert blocks.meant("divider") == ["resistor-divider"] == [blocks.get("divider").name]
        assert blocks.meant("i2c_pull_up") == ["i2c-pull-ups"]
        assert blocks.meant("ldo") == ["ldo-adjustable", "ldo-fixed"]
        with pytest.raises(BlockError, match="'ldo' can be ldo-adjustable or ldo-fixed"):
            blocks.get("ldo")

    @pytest.mark.parametrize("changes, message", [
        ({"name": "../elsewhere"}, "cannot be a name here"),
        ({"changes": []}, "needs changes"),
        ({"author": "me"}, "has 'author', which is not used"),
        ({"parameters": [{"name": "vin", "description": "Input", "unit": "V"}]}, "vin needs a default, or an example"),
        ({"ports": [{"name": "IN", "description": "Input"}]}, "port IN needs a net"),
        ({"ports": [{"name": "IN", "description": "Input", "volts": "size"}]}, "volts of IN must be the name of a"),
        ({"calculation": [{"name": "size", "formula": "1"}]}, "'size' is used twice"),
        ({"calculation": [{"name": "r", "formula": "vin / nothing"}]}, "there is nothing called 'nothing'"),
        ({"changes": [{"action": "remove", "references": ["U1"]}]}, "a block cannot use remove"),
        ({"changes": [{"action": "add_block", "parts": [{"name": "r"}], "connections": [{}]}]},
         "Change 1 of the block is wrong: Part 1: lib_id is missing"),
        ({"changes": [{"action": "add_part"}]}, "There is no action 'add_part'"),
        ({"changes": [{"repeat": "1000", "items": [{}]}]}, "repeat must be a whole number up to 64"),
    ])
    def test_a_wrong_block_is_not_saved(self, changes, message):
        with pytest.raises(BlockError, match=message):
            blocks.save_block({**copy.deepcopy(BLOCK), **changes})
        assert not (kiassist_home() / "blocks").exists()


class TestBuiltIn:
    def test_all_of_them_are_there(self):
        found = blocks.list_blocks()
        assert tuple(block.name for block in found) == BUILT_IN
        for block in found:
            json.dumps(block.to_dict())  # what the model sees
            assert block.expand()[0]

    @pytest.mark.parametrize("name, parameters, ports, values", [
        ("ldo-adjustable", {"vin": "12V", "vout": "5V"}, {}, {"r1": "120", "r2": "357"}),
        ("ldo-adjustable", {"vin": "12V", "vout": "5V", "always": "5mA"}, {}, {"r1": "240", "r2": "715"}),
        ("led-indicator", {"color": "red", "current": "10mA"}, {"IN": "+5V"}, {"r": "330"}),
        ("led-indicator", {"forward": "2.8V", "current": "1mA"}, {"IN": "+3V3"}, {"r": "560"}),
        ("i2c-pull-ups", {"capacitance": "200pF"}, {}, {"r1": "1.2k", "r2": "1.2k"}),
        ("resistor-divider", {"vin": "10V", "vout": "1V"}, {}, {"r1": "93.1k", "r2": "10k"}),
        ("rc-low-pass", {"cutoff": "10kHz", "resistance": "1k"}, {}, {"r": "1.1k", "c": "15nF"}),
        ("crystal", {"load": "18pF"}, {}, {"c1": "27pF", "c2": "27pF"}),
    ])
    def test_values(self, name, parameters, ports, values):
        parts = {part["name"]: part.get("value") for part in blocks.expand(name, parameters, ports)[0][0]["parts"]}
        assert {part: parts[part] for part in values} == values

    @pytest.mark.parametrize("name, parameters, message", [
        ("ldo-fixed", {"vin": "12V"}, "works from 2.5 V to 6 V, not from 12V"),
        ("ldo-fixed", {"vin": "3.5V"}, "needs an input of 3.7V or more"),
        ("ldo-fixed", {"current": "600mA"}, "Use a switching regulator"),
        ("ldo-adjustable", {"vin": "7V", "vout": "5V"}, "Use at least 8V"),
        ("led-indicator", {"color": "blue", "supply": "3V"}, "not enough for a blue LED"),
        ("i2c-pull-ups", {"capacitance": "400pF"}, "no resistor is right"),
        ("reverse-polarity", {"vin": "48V"}, "from 2.5 V to 24 V"),
        ("resistor-divider", {"vin": "3V", "vout": "5V"}, "lower than its input"),
        ("crystal", {"load": "5pF"}, "Choose a crystal with a higher load"),
        ("connector-esd", {"signals": list("ABCDEFGHI")}, "up to 8 signals"),
    ])
    def test_limits(self, name, parameters, message):
        with pytest.raises(BlockError, match=message):
            blocks.expand(name, parameters)

    @pytest.mark.parametrize("vin", [5, 12, 48])
    @pytest.mark.parametrize("vout", [0.6, 1.1, 1.8, 3.3])
    def test_divider_stays_below_what_an_adc_takes(self, vin, vout):
        [change], notes = blocks.expand("resistor-divider", {"vin": f"{vin}V", "vout": f"{vout}V"})
        r1, r2 = (parse_value(part["value"]) for part in change["parts"])
        assert 0.95 * vout < vin * r2 / (r1 + r2) < vin * r2 * 1.01 / (r1 * 0.99 + r2 * 1.01) <= vout
        assert "highest output voltage with resistors of 1 %" in " ".join(notes)

    def test_zener_only_where_the_gate_needs_it(self):
        def parts(**ports: str) -> List[str]:
            return [part["name"] for part in blocks.expand("reverse-polarity", {}, ports)[0][0]["parts"]]

        assert "dz" not in parts(VOUT="+5V") and "dz" in parts(VOUT="+12V")


SYMBOLS = (
    "Device", "power", "Regulator_Linear", "Connector", "Connector_Generic", "Transistor_FET", "Diode", "Switch",
)
FOOTPRINTS = (
    "Resistor_SMD", "Capacitor_SMD", "LED_SMD", "Diode_SMD", "Package_TO_SOT_SMD", "Connector_USB", "Crystal",
    "Button_Switch_SMD", "Connector_PinHeader_2.54mm",
)

#: The pins of each net, with the defaults.  Nets without a name start with a space.
NETS: Dict[str, Dict[str, str]] = {
    "connector-esd": {"+3V3": "J1.1", "SDA": "D1.1 J1.2", "SCL": "D2.1 J1.3", "GND": "D1.2 D2.2 J1.4"},
    "crystal": {"OSC_IN": "C1.1 Y1.1", "OSC_OUT": "C2.1 Y1.3", "GND": "C1.2 C2.2 Y1.2 Y1.4"},
    "decoupling": {"+3V3": "C1.1 C2.1 C3.1 C4.1 C5.1", "GND": "C1.2 C2.2 C3.2 C4.2 C5.2"},
    "i2c-pull-ups": {"+3V3": "R1.1 R2.1", "SDA": "R1.2", "SCL": "R2.2"},
    "ldo-adjustable": {
        "+12V": "C1.1 U1.3", "+5V": "C2.1 R1.1 U1.2", " 1": "R1.2 R2.1 U1.1", "GND": "C1.2 C2.2 R2.2",
    },
    "ldo-fixed": {"+5V": "C1.1 U1.1 U1.3", "+3V3": "C2.1 U1.5", "GND": "C1.2 C2.2 U1.2"},
    "led-indicator": {"+3V3": "R1.1", " 1": "D1.2 R1.2", "GND": "D1.1"},
    "rc-low-pass": {"IN": "R1.1", "OUT": "C1.1 R1.2", "GND": "C1.2"},
    "reset-button": {"+3V3": "R1.1", "NRST": "C1.1 R1.2 SW1.1", "GND": "C1.2 SW1.2"},
    "resistor-divider": {"+12V": "R1.1", "VSENSE": "R1.2 R2.1", "GND": "R2.2"},
    "reverse-polarity": {"VIN": "Q1.3", "+5V": "Q1.2", " 1": "Q1.1 R1.1", "GND": "R1.2"},
    "usb-c-sink": {
        "VBUS": "C1.1 J1.A9 J1.B9", " 1": "J1.A5 R1.1", " 2": "J1.B5 R2.1",
        "GND": "C1.2 J1.A12 J1.B12 J1.SH R1.2 R2.2",
    },
}
#: What ERC says about a net that nothing else is on yet.
OPEN_PORT = re.compile(
    r"(?:Input(?: Power)? pin not driven by any Output(?: Power)? pins|Label connected to only one pin): (.*)"
)


@pytest.fixture(scope="session")
def _kicad_settings(tmp_path_factory):
    return write_settings(tmp_path_factory.mktemp("kicad-settings"), SYMBOLS, FOOTPRINTS)


@pytest.mark.kicad
class TestDrawn:
    @pytest.mark.parametrize("name", BUILT_IN)
    def test_in_an_empty_project(self, name, tmp_path):
        changes, _ = blocks.expand(name)
        draft = drafts.make(str(empty_schematic(tmp_path / "empty")), changes, blocks.nets_of(changes))
        assert not draft.notes

        ports = [port["net"] for port in blocks.get(name).to_dict()["ports"]]
        for issue in draft.new_issues:
            said = OPEN_PORT.fullmatch(str(issue))
            assert said, f"ERC: {issue}"
            assert re.sub(r"^label | symbol$", "", said[1]) in ports

        with opened(draft) as schematic:
            assert [str(issue) for issue in check_legibility(schematic)] == []
            pins = defaultdict(list)
            for (reference, pin), net in pin_nets(schematic).items():
                if not reference.startswith("#") and not net.startswith("unconnected-"):
                    pins[net.rsplit("/", 1)[-1]].append(f"{reference}.{pin}")
            footprints = {
                (symbol.reference, symbol.footprint_field.text.value) for symbol in schematic.get_symbols()
                if not symbol.reference.startswith("#")
            }
        named = {net: " ".join(sorted(found)) for net, found in pins.items()}
        assert sorted(named.values()) == sorted(NETS[name].values())
        assert all(named[net] == wanted for net, wanted in NETS[name].items() if not net.startswith(" "))
        self._check_pads(footprints, " ".join(named.values()).split())

    @staticmethod
    def _check_pads(footprints: Any, used: List[str]) -> None:
        """Each part has a footprint of KiCad's with a pad for every pin that is used."""
        for reference, footprint in footprints:
            library, _, name = footprint.partition(":")
            path = libraries() / "footprints" / f"{library}.pretty" / f"{name}.kicad_mod"
            assert path.is_file(), f"{reference} has the footprint {footprint!r}"
            pads = footprint_pad_numbers(path.read_text(encoding="utf-8"))
            missing = [pin for pin in used if pin.startswith(f"{reference}.") and pin.partition(".")[2] not in pads]
            assert not missing

    @pytest.mark.parametrize("name, parameters, ports", [
        ("connector-esd", {"signals": ["TX", "RX", "CTS", "RTS", "SDA", "SCL", "IRQ", "BUTTON"]}, {"VCC": "+5V"}),
        ("decoupling", {"count": 12}, {"VCC": "+1V8"}),
        ("ldo-fixed", {"vout": "1.8V"}, {"VIN": "VBUS", "EN": "PWR_EN"}),
        ("reverse-polarity", {}, {"VIN": "VBAT", "VOUT": "+12V"}),
        ("resistor-divider", {"filter": "100nF"}, {"IN": "VBAT"}),
    ])
    def test_with_everything_that_is_optional(self, name, parameters, ports, tmp_path):
        changes, _ = blocks.expand(name, parameters, ports)
        draft = drafts.make(str(empty_schematic(tmp_path / "empty")), changes, blocks.nets_of(changes))
        assert all(OPEN_PORT.fullmatch(str(issue)) for issue in draft.new_issues)
        with opened(draft) as schematic:
            assert [str(issue) for issue in check_legibility(schematic)] == []

    def test_a_supply_from_usb(self, tmp_path):
        """Blocks connect by the names of their nets, and ERC has nothing to say."""
        changes = blocks.expand("usb-c-sink")[0] + blocks.expand("ldo-fixed", ports={"VIN": "VBUS"})[0]
        changes += blocks.expand("led-indicator")[0]
        draft = drafts.make(str(empty_schematic(tmp_path / "empty")), changes)
        assert [str(issue) for issue in draft.new_issues] == []
        with opened(draft) as schematic:
            nets = pin_nets(schematic)
            assert not check_legibility(schematic)
        assert nets["U1", "1"] == nets["J1", "A9"] and nets["U1", "5"] == nets["R3", "1"]
