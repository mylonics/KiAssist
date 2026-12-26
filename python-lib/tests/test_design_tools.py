"""Tests for the tools about what a design does, and for datasheets and calculations."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any, Dict

import pytest

from kiassist_utils import datasheets, mcp_server
from kiassist_utils.datasheets import Datasheet
from kiassist_utils.kicad import bom as bom_module
from kiassist_utils.kicad.bom import bill_of_materials
from kiassist_utils.kicad.circuit import Circuit, Part, Pin
from kiassist_utils.kicad.fabrication import NotReady
from kiassist_utils.kicad.findings import Dismissals
from kiassist_utils.kicad.order_check import STANDARD_LIMITS, Gate, GateItem
from kiassist_utils.kicad.session import KiCadError
from kiassist_utils.mcp_server import in_process_call
from kiassist_utils.tool_policy import Access, review
from kiassist_utils.tool_texts import outcome


def call(tool: str, **arguments: Any) -> Dict[str, Any]:
    return asyncio.run(in_process_call(tool, arguments))


CIRCUIT = Circuit([
    Part("U1", value="LM358", lib_id="Amplifier_Operational:LM358", pins=[
        Pin("U1", "8", "V+", kind="power_in", net="+5V"), Pin("U1", "4", "V-", kind="power_in", net="GND"),
    ]),
    Part("J1", value="Screw_Terminal", lib_id="Connector:Screw_Terminal_01x02", pins=[
        Pin("J1", "1", kind="passive", net="+5V"), Pin("J1", "2", kind="passive", net="GND"),
    ]),
])


@pytest.fixture
def schematic(tmp_path, monkeypatch) -> str:
    """The path of a schematic with an amplifier that has no capacitor."""
    for name in ("board.kicad_pro", "board.kicad_sch"):
        (tmp_path / name).write_text("")
    monkeypatch.setattr(mcp_server, "read_circuit", lambda path: CIRCUIT)
    return str(tmp_path / "board.kicad_sch")


def test_design_check(schematic, tmp_path):
    answer = call("design_check", path=schematic)
    [finding] = answer["data"]["findings"]
    assert finding["rule"] == "missing-decoupling" and finding["references"] == ["U1"]
    assert outcome("design_check", json.dumps(answer), False) == "1 finding"
    Dismissals(tmp_path).dismiss(finding["id"], finding["message"], "It is on the other board")
    data = call("design_check", path=schematic)["data"]
    assert data["findings"] == [] and data["dismissed"][0]["reason"] == "It is on the other board"


def test_requirements(schematic):
    added = call(
        "project_requirement", project_path=schematic, action="add", text="At least 100 uF on +5V", kind="min_capacitance",
        net="+5V", value="100uF",
    )["data"]
    assert added["changed"]["id"] == added["requirements"][0]["id"]
    assert any("At least 100 uF" in finding["message"] for finding in call("design_check", path=schematic)["data"]["findings"])
    wrong = call("project_requirement", project_path=schematic, action="add", text="Small parts", kind="package_sizes")
    assert wrong["status"] == "error" and "packages" in wrong["message"]
    listed = call("project_requirement", project_path=schematic, action="list")["data"]
    assert listed["changed"] is None and len(listed["requirements"]) == 1
    gone = call("project_requirement", project_path=schematic, action="remove", requirement_id=added["changed"]["id"])
    assert gone["data"]["requirements"] == []


def test_only_changed_requirements_ask():
    assert review("project_requirement", {"action": "list", "project_path": "/p"}).access is Access.READ
    change = review("project_requirement", {"action": "add", "text": "At least 100 uF on +5V", "project_path": "/p"})
    assert change.access is Access.WRITE and change.summary == "Change the requirements: add At least 100 uF on +5V"


def test_supplies_and_pins(schematic):
    rails = {rail["net"]: rail for rail in call("design_power_tree", path=schematic)["data"]["rails"]}
    assert rails["+5V"]["volts"] == 5 and [load["part"] for load in rails["+5V"]["loads"]] == ["U1"]
    pins = call("design_pinout", path=schematic, reference="U1")["data"]["pins"]
    assert {pin["pin"]: pin["net"] for pin in pins} == {"4": "GND", "8": "+5V"}
    assert call("design_pinout", path=schematic, reference="U7")["message"] == "There is no part U7 in this design."


def test_calculate():
    data = call("calculate", kind="divider", inputs={"vref": "0.8V", "vout": "3.3V", "total": "100k"})["data"]
    assert abs(data["results"][0]["error_percent"]) < 1
    assert "There is no calculation" in call("calculate", kind="magic", inputs={})["message"]


def test_datasheet_errors_say_what_to_do(schematic):
    message = call("datasheet_read", source="", project_path=schematic)["message"]
    assert "a web address" in message


def test_firmware_pins(tmp_path, monkeypatch):
    controller = Circuit([
        Part("U1", value="ESP32-WROOM-32", lib_id="RF_Module:ESP32-WROOM-32", pins=[
            Pin("U1", "1", "GND", kind="power_in", net="GND"), Pin("U1", "33", "IO21", net="/SDA"),
            Pin("U1", "36", "IO22", net="/SCL"),
        ]),
        Part("U2", value="BME280", pins=[Pin("U2", "3", "SDI", net="/SDA"), Pin("U2", "4", "SCK", net="/SCL")]),
    ])
    monkeypatch.setattr(mcp_server, "read_circuit", lambda path: controller)
    path, main = str(tmp_path / "board.kicad_sch"), tmp_path / "main.cpp"
    main.write_text("#define PIN_SDA 22\n#define PIN_SCL 21\n")
    answer = call("design_firmware_pins", path=path, firmware=str(main), reference="U1")
    assert answer["data"]["result"] == "differs" and len(answer["data"]["wrong"]) == 2
    assert outcome("design_firmware_pins", json.dumps(answer), False) == "2 pins differ"
    main.write_text("#define PIN_SDA 21\n#define PIN_SCL 22\n")
    answer = call("design_firmware_pins", path=path, firmware=str(main), reference="U1")
    assert outcome("design_firmware_pins", json.dumps(answer), False) == "2 pins match"
    # From the folder of the project, or all that is in there.
    for firmware in ("main.cpp", ""):
        assert call("design_firmware_pins", path=path, firmware=firmware, reference="U1")["data"]["result"] == "matches"
    gone = call("design_firmware_pins", path=path, firmware="../gone", reference="U1")["message"]
    assert "no firmware at" in gone and "have code: main.cpp" in gone
    main.write_text("#define PIN_SDA A7\n")
    answer = call("design_firmware_pins", path=path, reference="U1")
    assert answer["data"]["result"] == "nothing was compared"
    assert outcome("design_firmware_pins", json.dumps(answer), False) == "Nothing could be compared"


class TestPartCheck:
    ROWS = [{"pin": "4", "name": "V-"}, {"pin": "8", "name": "V+"}]

    @pytest.fixture(autouse=True)
    def datasheet(self, monkeypatch):
        self.asked = []

        def find(source, project):
            self.asked.append(source)
            return Datasheet("ab12", Path("lm358.pdf"), "https://maker.example/lm358.pdf", "LM358", 20, "2026-12-24", Path())

        monkeypatch.setattr(datasheets, "find_datasheet", find)
        monkeypatch.setattr(datasheets, "read_pages", lambda sheet, pages: {
            "pages": [{"page": 3, "text": "Pin Functions\n4 V- Negative supply\n8 V+ Positive supply"}],
        })

    def test_a_part_that_matches_is_kept(self, schematic, tmp_path):
        answer = call("part_check_pins", project_path=schematic, reference="U1", pins=self.ROWS, pages="3")
        assert answer["data"]["result"] == "matches" and answer["data"]["datasheet"]["title"] == "LM358"
        assert self.asked == ["U1"] and outcome("part_check_pins", json.dumps(answer), False) == "U1 matches"
        kept = json.loads((tmp_path / ".kiassist" / "part_checks.json").read_text())["parts"]
        assert [(one["part"], one["result"], one["pages"]) for one in kept.values()] == [("U1", "matches", [3])]

    def test_swapped_supplies(self, schematic):
        rows = [{"pin": "4", "name": "V+"}, {"pin": "8", "name": "V-"}]
        answer = call("part_check_pins", project_path=schematic, reference="U1", pins=rows, pages="3", datasheet="ab12")
        assert self.asked == ["ab12"] and answer["data"]["result"] != "matches"

    def test_what_is_missing(self, schematic):
        ask = lambda **more: call("part_check_pins", project_path=schematic, pins=self.ROWS, pages="3", **more)["message"]  # noqa: E731
        assert "reference of a part" in ask()
        assert "which datasheet" in ask(symbol="Device:R", footprint="Resistor_SMD:R_0402_1005Metric")
        assert ask(reference="U7") == "There is no part U7."


@pytest.mark.kicad
def test_the_tools_for_a_board(tmp_path):
    """With KiCad: what they read and write, from the schematic of a project as well."""
    shutil.copytree(Path(__file__).parent / "fixtures" / "kicad11", tmp_path / "kicad11")
    path = str(tmp_path / "kicad11" / "kicad11.kicad_sch")
    rules = call("pcb_get_rules", path=path)
    assert rules["data"]["net_classes"][0]["name"] == "Default" and rules["data"]["minimums"]["track_width"] >= 0
    assert outcome("pcb_get_rules", json.dumps(rules), False).startswith("1 net class")
    score = call("pcb_score_placement", path=path)
    assert score["data"]["connections"] >= 0 and " mm of connections" in outcome("pcb_score_placement", json.dumps(score), False)
    plan = call("design_bench_plan", path=path)
    assert plan["data"]["steps"] and outcome("design_bench_plan", json.dumps(plan), False).endswith(" steps")


def test_the_router_is_installed_by_its_tool(monkeypatch):
    monkeypatch.setattr(mcp_server, "install_router", lambda: {"installed": True, "name": "KiCadRoutingTools", "version": "1.2"})
    answer = call("router_install")
    assert outcome("router_install", json.dumps(answer), False) == "KiCadRoutingTools 1.2 is ready"

    def fail():
        raise KiCadError("There is no internet.")

    monkeypatch.setattr(mcp_server, "install_router", fail)
    assert call("router_install") == {"status": "error", "message": "There is no internet."}


class TestOrder:
    def test_what_is_in_the_way_is_for_the_user_to_accept(self, schematic):
        plain = review("order_files", {"path": schematic})
        assert not plain.always_ask and plain.summary == "Make the files to order the board"
        despite = review("order_files", {"path": schematic, "accepted": {"unrouted-1": "They are test points"}})
        assert despite.access is Access.WRITE and despite.always_ask
        assert despite.summary.endswith("although unrouted-1: They are test points")

    def test_the_parts(self, schematic, monkeypatch):
        monkeypatch.setattr(mcp_server, "read_bom", lambda path, boards, prices, progress: bill_of_materials(CIRCUIT, boards))
        data = call("design_bom", path=schematic, boards=5)["data"]
        assert data["lines"][0]["needed"] == 5 and outcome("design_bom", json.dumps({"data": data}), False) == "2 parts"

    def test_the_parts_as_a_file(self, schematic, monkeypatch):
        monkeypatch.setattr(bom_module, "read_bom", lambda path, boards, prices, progress: bill_of_materials(CIRCUIT, boards))
        folder = Path(schematic).parent
        first = call("design_bom_file", path=schematic, boards=5)
        file = Path(first["data"]["file"])
        assert file.parent == folder and file.name.endswith("_bom.csv") and "Screw_Terminal" in file.read_text("utf-8-sig")
        assert first["data"]["part_count"] == 2 and "lines" not in first["data"]
        assert outcome("design_bom_file", json.dumps(first), False) == file.name
        # Its own file is replaced, one with other columns is not.
        assert call("design_bom_file", path=schematic)["data"]["file"] == str(file)
        file.write_text("Mine,Costs\nR1,2\n")
        second = Path(call("design_bom_file", path=schematic)["data"]["file"])
        assert second.name.endswith("_bom_kiassist.csv") and file.read_text() == "Mine,Costs\nR1,2\n"
        assert call("design_bom_file", path=schematic)["data"]["file"] == str(second)
        assert review("design_bom_file", {"path": schematic}).access is Access.WRITE

    def test_a_blocker(self, schematic, monkeypatch):
        gate = Gate(
            "board", "", [GateItem("unrouted-1", "blocker", "5 connections are not routed.")], [], STANDARD_LIMITS[2],
            "11.0.0", "",
        )

        def refuse(path, options):
            assert options.accepted == {}
            raise NotReady(gate, gate.blockers)

        monkeypatch.setattr(mcp_server, "check_for_order", lambda path, bom: gate)
        monkeypatch.setattr(mcp_server, "make_package", refuse)
        data = call("order_check", path=schematic)["data"]
        assert not data["ready"] and data["items"][0]["id"] == "unrouted-1"
        assert "not routed" in call("order_files", path=schematic)["message"]

    def test_only_kicad_files(self, tmp_path):
        for tool in (
            "design_bom", "order_check", "order_files", "design_compare", "simulate_circuit", "design_bench_plan",
            "pcb_get_rules", "pcb_score_placement", "board_fit_print", "design_bom_file",
        ):
            assert call(tool, path=str(tmp_path / "notes.txt"))["status"] == "error"
