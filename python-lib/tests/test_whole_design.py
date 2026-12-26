"""The schematic tools look at a design with all its sheets, whichever file they are given."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
from pathlib import Path

import pytest

from kiassist_utils import validation
from kiassist_utils.context.project_context import get_raw_context
from kiassist_utils.kicad.circuit import read_circuit, rough_circuit
from kiassist_utils.kicad.design import KiCadError, find_design
from kiassist_utils.kicad.drafts import drafts
from kiassist_utils.mcp_server import in_process_call

from .kicad_drawings import write_settings

ROOT = "11111111-0000-0000-0000-000000000000"
LIBRARY = """(lib_symbols
  (symbol "Device:R" (pin_numbers (hide yes)) (property "Reference" "R" (at 0 0 0))
    (symbol "R_1_1"
      (pin passive line (at 0 3.81 270) (length 1.27) (name "~") (number "1"))
      (pin passive line (at 0 -3.81 90) (length 1.27) (name "~") (number "2"))))
  (symbol "power:GND" (power) (property "Reference" "#PWR" (at 0 0 0))
    (symbol "GND_1_1" (pin power_in line (at 0 0 270) (length 0) (name "GND") (number "1")))))"""


def resistor(at: tuple, value: str, references: dict, number: int) -> str:
    uses = "".join(f'(path "{path}" (reference "{reference}") (unit 1))' for path, reference in references.items())
    first = next(iter(references.values()))
    return f"""(symbol (lib_id "Device:R") (at {at[0]} {at[1]} 0) (unit 1) (in_bom yes) (on_board yes) (dnp no)
      (uuid "33333333-0000-0000-0000-00000000000{number}")
      (property "Reference" "{first}" (at 0 0 0)) (property "Value" "{value}" (at 0 0 0))
      (property "Footprint" "Resistor_SMD:R_0402_1005Metric" (at 0 0 0)) (property "MPN" "RC0402-{value}" (at 0 0 0))
      (instances (project "demo" {uses})))"""


def ground(at: tuple, path: str, number: int) -> str:
    return f"""(symbol (lib_id "power:GND") (at {at[0]} {at[1]} 0) (unit 1) (uuid "44444444-0000-0000-0000-00000000000{number}")
      (property "Reference" "#PWR0{number}" (at 0 0 0)) (property "Value" "GND" (at 0 0 0))
      (instances (project "demo" (path "{path}" (reference "#PWR0{number}") (unit 1)))))"""


def sheet_symbol(name: str, number: int) -> str:
    return f"""(sheet (at {number * 40} 100) (size 20 10) (uuid "22222222-0000-0000-0000-00000000000{number}")
      (property "Sheetname" "{name}" (at 0 0 0)) (property "Sheetfile" "sheets/channel.kicad_sch" (at 0 0 0))
      (instances (project "demo" (path "/{ROOT}" (page "{number + 1}")))))"""


def sheet_file(uuid: str, *items: str) -> str:
    return f'(kicad_sch (version 20250114) (generator "eeschema") (uuid "{uuid}") (paper "A4") {LIBRARY} {" ".join(items)})'


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    """A design with one part on its first sheet, and a sheet that is used twice."""
    folder = tmp_path / "demo"
    (folder / "sheets").mkdir(parents=True)
    (folder / "demo.kicad_pro").write_text(json.dumps({"meta": {"version": 3}}))
    first, second = (f"/{ROOT}/22222222-0000-0000-0000-00000000000{n}" for n in (1, 2))
    (folder / "demo.kicad_sch").write_text(sheet_file(
        ROOT, resistor((100, 50), "1k", {f"/{ROOT}": "R1"}, 1), ground((100, 53.81), f"/{ROOT}", 1),
        '(global_label "SUPPLY" (shape input) (at 100 46.19 90) (uuid "55555555-0000-0000-0000-000000000001"))',
        sheet_symbol("Left", 1), sheet_symbol("Right", 2),
        '(sheet_instances (path "/" (page "1")))',
    ))
    (folder / "sheets" / "channel.kicad_sch").write_text(sheet_file(
        "66666666-0000-0000-0000-000000000000",
        resistor((100, 50), "4k7", {first: "R2", second: "R10"}, 2),
        '(label "OUT" (at 100 53.81 0) (uuid "55555555-0000-0000-0000-000000000002"))',
        '(global_label "SUPPLY" (shape input) (at 100 46.19 90) (uuid "55555555-0000-0000-0000-000000000003"))',
    ))
    return folder


def call(tool: str, **arguments) -> dict:
    return asyncio.run(in_process_call(tool, arguments))


@pytest.fixture(params=["", "demo.kicad_pro", "demo.kicad_sch", "sheets/channel.kicad_sch"])
def path(request, project) -> str:
    return str(project / request.param)


def test_every_path_leads_to_the_whole_design(path):
    overview = call("schematic_open", path=path)["data"]
    assert overview["component_count"] == 3
    assert [(s["sheet"], s["file"], s["components"]) for s in overview["sheets"]] == [
        ("/", "demo.kicad_sch", 1), ("/Left/", "channel.kicad_sch", 1), ("/Right/", "channel.kicad_sch", 1),
    ]
    parts = call("schematic_search", path=path)["data"]
    assert [(part["reference"], part["sheet"]) for part in parts] == [("R1", "/"), ("R2", "/Left/"), ("R10", "/Right/")]
    assert "R10" in call("schematic_get_symbol", path=path, reference="r10")["data"]["reference"]


def test_search(project):
    def found(**what) -> list:
        return [part["reference"] for part in call("schematic_search", path=str(project), **what)["data"]]

    assert found(query="4k7 0402") == ["R2", "R10"]
    assert found(query="r1") == ["R1", "R10"]  # the exact one first
    assert found(query="4k7", sheet="Right") == ["R10"]
    assert found(query="rc0402-1k") == ["R1"]  # a field of the part
    assert found(query="4k7 0603") == []


def test_a_search_for_a_net_says_that_it_is_one(project):
    """Else a model that looks for a supply takes it for missing."""
    answer = call("schematic_search", path=str(project), query="supply")
    assert answer["data"] == [] and "nets with it: SUPPLY" in answer["note"] and "schematic_get_nets" in answer["note"]
    assert "nets with it" not in call("schematic_search", path=str(project), query="nothing_like_it").get("note", "")


def test_a_search_that_finds_many_leaves_out_their_fields(project, monkeypatch):
    few = call("schematic_search", path=str(project), query="4k7")
    assert "fields" in few["data"][0] and "left out" not in few.get("note", "")
    monkeypatch.setattr("kiassist_utils.mcp_server._WHOLE_PARTS", 1)
    many = call("schematic_search", path=str(project), query="4k7")
    assert [set(part) for part in many["data"]] == [{"reference", "value", "footprint", "sheet"}] * 2
    assert many["note"].endswith("2 parts match, so their fields are left out. More words, or a sheet, find fewer.")


def test_nets_without_kicad_say_what_is_missing(project):
    answer = call("schematic_get_nets", path=str(project))
    assert answer["data"] == {
        "/Left/OUT": ["R2:2"], "/Right/OUT": ["R10:2"], "GND": ["R1:2"], "SUPPLY": ["R1:1", "R2:1", "R10:1"],
    }
    assert "KiCad did not work out the nets" in answer["note"]
    assert list(call("schematic_get_nets", path=str(project), net="out")["data"]) == ["/Left/OUT", "/Right/OUT"]


def test_pins(project):
    pins = call("schematic_find_pins", path=str(project), reference="R1")["data"]
    assert [(pin["reference"], pin["number"], pin["net"]) for pin in pins] == [("R1", "1", "SUPPLY"), ("R1", "2", "GND")]
    assert {pin["reference"] for pin in call("schematic_find_pins", path=str(project), type="passive")["data"]} == {"R1", "R2", "R10"}


def test_a_folder_needs_exactly_one_project(project):
    assert find_design(project).root == project / "demo.kicad_sch"
    (project / "other.kicad_pro").write_text("{}")
    with pytest.raises(KiCadError, match="more than one project: demo.kicad_pro, other.kicad_pro"):
        find_design(project)
    assert "no KiCad project" in call("schematic_open", path=str(project / "sheets"))["message"]


def test_a_sheet_can_be_read_when_its_project_cannot(project):
    (project / "demo.kicad_pro").write_text(json.dumps(
        {"schematic": {"top_level_sheets": [{"filename": "demo.kicad_sch"}, {"filename": "more.kicad_sch"}]}}
    ))
    assert call("schematic_open", path=str(project / "demo.kicad_sch"))["data"]["component_count"] == 3
    assert "2 top-level sheets" in call("schematic_open", path=str(project / "demo.kicad_pro"))["message"]


def test_a_missing_sheet_does_not_hide_the_others(project):
    (project / "sheets" / "channel.kicad_sch").unlink()
    assert [part["reference"] for part in call("schematic_search", path=str(project))["data"]] == ["R1"]


def test_lint_looks_at_every_sheet(project):
    file = project / "sheets" / "channel.kicad_sch"
    file.write_text(file.read_text().replace('"Value" "4k7"', '"Value" ""'))
    [kind] = call("schematic_lint", path=str(project))["data"]["kinds"]
    assert kind["code"] == "missing_value" and "sheet /Left/" in kind["findings"][0]


def test_erc_says_which_supply_a_power_symbol_is(project, monkeypatch):
    def report(command, target, timeout=0):
        items = [{"description": f"Symbol {name} Pin 1 [Power input, Line]"} for name in ("#PWR01", "#PWR077", "R1")]
        return json.dumps({"sheets": [{"path": "/", "violations": [{"type": "power_pin_not_driven", "severity": "error", "items": items}]}]}), ""

    monkeypatch.setattr(validation, "_find_kicad_cli", lambda: "kicad-cli")
    monkeypatch.setattr(validation, "_make_report", report)
    [kind] = call("schematic_run_erc", path=str(project))["data"]["kinds"]
    assert kind["findings"] == [
        "Symbol #PWR01 (GND) Pin 1 [Power input, Line]; Symbol #PWR077 Pin 1 [Power input, Line]; Symbol R1 Pin 1 [Power input, Line]",
    ]


def test_the_prompt_names_the_sheet_of_a_part(project):
    text = get_raw_context(project)
    assert "| R10 | 4k7 |  | R_0402_1005Metric | /Right/ |" in text and "(3 components)" in text


def test_a_part_with_several_units_counts_once(tmp_path):
    units = "".join(
        f'(symbol (lib_id "A:Dual") (at {unit}0 0 0) (unit {unit}) (property "Reference" "U1") (property "Value" "Dual"))' for unit in (1, 2, 3)
    )
    (tmp_path / "a.kicad_pro").write_text("{}")
    (tmp_path / "a.kicad_sch").write_text(f'(kicad_sch (version 20250114) (generator "eeschema") {units})')
    assert "`a.kicad_sch` — 1 component(s)" in get_raw_context(tmp_path / "a.kicad_pro")


def test_every_part_without_a_number_counts(tmp_path):
    parts = "".join(
        f'(symbol (lib_id "A:R") (at {n}0 0 0) (unit 1) (uuid "{n}") (property "Reference" "R?") (property "Value" "1k"))' for n in (1, 2, 3)
    )
    (tmp_path / "a.kicad_pro").write_text("{}")
    (tmp_path / "a.kicad_sch").write_text(f'(kicad_sch (version 20250114) (generator "eeschema") {parts})')
    assert "`a.kicad_sch` \u2014 3 component(s)" in get_raw_context(tmp_path / "a.kicad_pro")


@pytest.mark.kicad
def test_a_part_that_is_added_to_a_sheet_that_is_used_twice(project, tmp_path, monkeypatch):
    """KiCad gives both the same reference, so the one that nobody asked for gets the next free one."""
    home = tmp_path / "settings"
    home.mkdir()
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(write_settings(home, ("Device", "power"), ())))
    changes = [
        {"action": "add_symbol", "lib_id": "Device:C", "name": "c", "value": "1uF", "sheet": "/Left/", "x": 130, "y": 50},
        {"action": "connect", "pins": ["c.1"], "net": "SUPPLY"},
    ]
    draft = drafts.make(str(project), changes)
    assert draft.nets == {("C1", "1"): ("", "SUPPLY"), ("C2", "1"): ("", "SUPPLY")}
    assert "and with it C2 on /Right/, which is the same drawing" in draft.sentences[0]
    drafts.place(draft.id)
    parts = read_circuit(project).parts
    assert {name: part.sheet for name, part in parts.items() if part.value == "1uF"} == {"C1": "/Left/", "C2": "/Right/"}


@pytest.mark.kicad
def test_each_use_of_a_sheet_gets_its_own_numbers(project):
    """The same symbol is there twice."""
    sheet = project / "sheets" / "channel.kicad_sch"
    sheet.write_text(sheet.read_text().replace('"R2"', '"R?"').replace('"R10"', '"R?"'))
    draft = drafts.make(str(project), [{"action": "renumber", "by": "missing"}], [])
    assert draft.sentences == ["Give a number to 2 parts: R2 (4k7), R3 (4k7)"] and draft.nets == {}
    drafts.place(draft.id)
    parts = read_circuit(project).parts
    assert {name: (part.sheet, part.shared_by) for name, part in parts.items()} == {"R1": ("/", 1), "R2": ("/Left/", 1), "R3": ("/Right/", 1)}


@pytest.mark.kicad
def test_agrees_with_kicad(project):
    kicad, rough = read_circuit(project), rough_circuit(find_design(project))
    for reference, part in kicad.parts.items():
        other = rough.parts[reference]
        assert (part.value, part.footprint, part.sheet, part.places) == (other.value, other.footprint, other.sheet, other.places)
        assert part.unit_count == other.unit_count
        assert [(pin.id, pin.kind, pin.net) for pin in part.pins] == [(pin.id, pin.kind, pin.net) for pin in other.pins]
    assert set(kicad.parts) == set(rough.parts) and "note" not in call("schematic_get_nets", path=str(project))


@pytest.mark.kicad
def test_erc_of_a_sheet_is_that_of_the_design(project):
    def found(path: Path) -> list:
        report = call("schematic_run_erc", path=str(path))["data"]
        assert report["available"]
        # KiCad makes new ids and names another pin of the same net from run to run.
        return sorted(
            (kind["code"], re.split(r"; | Pin | \[", finding)[0]) for kind in report["kinds"] for finding in kind["findings"]
        )

    whole = found(project)
    assert any("/Left/" in place for _, place in whole)
    assert whole == found(project / "sheets" / "channel.kicad_sch")


def test_folder_of_a_board(tmp_path):
    shutil.copytree(Path(__file__).parent / "fixtures" / "kicad11", tmp_path / "kicad11")
    assert call("pcb_open", path=str(tmp_path / "kicad11"))["data"]["footprint_count"] > 0
