"""What a board has to get from its schematic, and other footprints for its parts."""

from __future__ import annotations

import re
import shutil
from types import SimpleNamespace

import pytest

from kiassist_utils import board_api
from kiassist_utils.kicad.board_sync import compare_with_schematic, other_footprints, pads_of
from kiassist_utils.kicad.circuit import Circuit, Part, Pin
from kiassist_utils.kicad.design import find_design
from kiassist_utils.kicad.drafts import _problems_of_update, drafts
from kiassist_utils.kicad_parser.pcb import PCBBoard, PCBFootprint, PCBPad
from tests.test_chat_streaming import api  # noqa: F401
from tests.test_part_library import REFERENCE

R0402, R0603, R0805 = (f"Resistor_SMD:R_{size}Metric" for size in ("0402_1005", "0603_1608", "0805_2012"))


def _part(reference: str, value: str = "10k", footprint: str = R0402, nets=("IN", "OUT"), **more) -> Part:
    pins = [Pin(reference, str(number), net=net) for number, net in enumerate(nets, start=1)]
    return Part(reference, value=value, footprint=footprint, pins=pins, **more)


def _on_board(reference: str, value: str = "10k", name: str = R0402, nets=("IN", "OUT"), **more) -> PCBFootprint:
    pads = [PCBPad(str(number), net=net) for number, net in enumerate(nets, start=1)]
    return PCBFootprint(name=name, reference=reference, value=value, pads=pads, **more)


class TestDifference:
    def test_nothing_to_do(self):
        found = compare_with_schematic(Circuit([_part("R1")]), PCBBoard(footprints=[_on_board("R1")]))
        assert found.to_dict() == {"new": [], "without_footprint": [], "gone": [], "changed": [], "same": 1}

    def test_parts_that_only_one_of_them_has(self):
        circuit = Circuit([_part("R10"), _part("R2"), _part("U1", "LM358", footprint=""), _part("TP1", on_board=False), _part("#PWR1")])
        board = PCBBoard(footprints=[_on_board("R7", "1k"), _on_board("H1", board_only=True), _on_board("")])
        found = compare_with_schematic(circuit, board)
        assert [one["reference"] for one in found.new] == ["R2", "R10"]
        assert found.new[0] == {"reference": "R2", "value": "10k", "footprint": "R_0402_1005Metric"}
        assert [one["reference"] for one in found.without_footprint] == ["U1"]
        assert found.gone == [{"reference": "R7", "value": "1k", "footprint": "R_0402_1005Metric"}]

    @pytest.mark.parametrize("there, what", [
        ({"value": "22k"}, ["value 22k becomes 10k"]),
        ({"name": R0603}, ["footprint R_0603_1608Metric becomes R_0402_1005Metric"]),
        ({"nets": ("IN", "GND")}, ["pad 2 goes to OUT"]),
        ({"nets": ("IN", "")}, ["pad 2 goes to OUT"]),
        ({"value": "", "nets": ("OUT", "IN")}, ["value none becomes 10k", "pad 1 goes to IN", "pad 2 goes to OUT"]),
    ])
    def test_parts_that_are_not_alike(self, there, what):
        found = compare_with_schematic(Circuit([_part("R1")]), PCBBoard(footprints=[_on_board("R1", **there)]))
        assert [one["what"] for one in found.changed] == [what] and not found.same

    def test_pins_without_a_net(self):
        circuit = Circuit([_part("U1", nets=("", "A", "B", "C", "D"))])
        board = PCBBoard(footprints=[_on_board("U1", nets=("unconnected-(U1-Pad1)", "A", "B", "C", "D"))])
        assert compare_with_schematic(circuit, board).same == 1
        board.footprints[0].pads[0].net = "A"
        assert compare_with_schematic(circuit, board).changed[0]["what"] == ["pad 1 is not connected any more"]
        for pad in board.footprints[0].pads:
            pad.net = "X"
        assert compare_with_schematic(circuit, board).changed[0]["what"] == ["5 pads get another net"]


class TestFootprints:
    @pytest.fixture
    def index(self, tmp_path):
        """Libraries as the index knows them."""
        def write(library, name, pads):
            file = tmp_path / f"{library}-{name}.kicad_mod"
            file.write_text("".join(f'(pad "{pad}" smd rect (at 0 0))' for pad in pads))
            return {"library": library, "name": name, "path": str(file)}

        found = [
            write("Resistor_SMD", "R_1206", "12"), write("Resistor_SMD", "R_0402", "12"), write("Resistor_SMD", "R_0805_HandSolder", "12"),
            write("Resistor_SMD", "R_0805", "12"), write("Resistor_SMD", "R_Array_4x0402", "12345678"), write("Resistor_SMD", "Shunt", "12"),
            write("Package_SO", "SOIC-8", "12345678"), write("Package_SO", "TSSOP-8", "12345678"), write("Package_SO", "SOIC-8-1EP", "123456789"),
            write("Package_SO", "SOIC-14", "12345678"), {"library": "Package_SO", "name": "MSOP-8", "path": str(tmp_path / "gone")},
        ]
        return SimpleNamespace(
            list_library=lambda library, kind, max_results: [one for one in found if one["library"] == library],
            search_footprints=lambda words, max_results: [one for one in found if words in one["name"]],
        )

    def test_next_to_the_current_one(self, index):
        found = other_footprints("Resistor_SMD:R_0402", {"1", "2"}, index)
        assert [one["name"] for one in found] == ["R_0805", "R_1206", "R_0805_HandSolder"]
        assert found[0]["link"] == "Resistor_SMD:R_0805"

    def test_same_pads(self, index):
        found = other_footprints("Package_SO:SOIC-8", set("12345678"), index)
        assert [one["name"] for one in found] == ["TSSOP-8"]

    def test_by_words(self, index):
        assert [one["name"] for one in other_footprints("Mine:Odd", set("12345678"), index, "SO")] == ["SOIC-8", "TSSOP-8", "SOIC-14"]

    def test_numbers_of_pads(self):
        assert pads_of('(pad "1" smd) (pad A2 thru_hole) (pad "" np_thru_hole)') == {"1", "A2"}


class TestCalls:
    @pytest.fixture
    def window(self, api, tmp_path):  # noqa: F811
        project = tmp_path / "kicad11"
        shutil.copytree(REFERENCE, project)
        api._current_project_path = str(project)
        return api

    def test_without_a_board(self, api, tmp_path):  # noqa: F811
        assert "Open a project" in api.compare_board()["error"]
        for suffix in ("pro", "sch"):
            (tmp_path / f"psu.kicad_{suffix}").write_text("(kicad_sch)")
        api._current_project_path = str(tmp_path)
        result = api.compare_board()
        assert "no board yet" in result["error"] and not result["has_board"]
        assert "no board yet" in api.draft_board_update()["error"]

    def test_open_board_without_its_schematic(self, window, monkeypatch):
        """KiCad could not update the board, so the schematic is not changed either."""
        editor = SimpleNamespace(documents=[SimpleNamespace(kind="board")])
        monkeypatch.setattr(board_api, "editor_of", lambda design: editor)
        monkeypatch.setattr(drafts, "place", lambda draft_id: pytest.fail("placed"))
        assert "when the schematic is open too" in window.place_other_footprint("d1")["error"]

    def test_parts_that_get_no_other_footprint(self, window, monkeypatch):
        circuit = Circuit([_part("R1"), _part("R2", footprint=R0603), _part("U1", footprint="")])
        monkeypatch.setattr(board_api, "read_circuit", lambda path: circuit)
        for references, reason in {
            ("R1", "R2"): "R1 and R2 have different footprints", ("U1",): "U1 has no footprint yet", ("R9",): "no part R9", (): "Select a part",
        }.items():
            assert reason in window.find_other_footprints(references)["error"]

    @pytest.mark.kicad
    def test_from_schematic_to_board(self, window):
        """KiCad updates a board, and a part gets another footprint in both."""
        schematic, board = window._both()
        assert window.compare_board()["difference"]["new"] == []
        drafts.place(drafts.make(schematic, [
            {"action": "add_symbol", "lib_id": "Device:C", "name": "bypass", "near": "U1", "value": "100nF",
             "footprint": "Capacitor_SMD:C_0402_1005Metric"},
        ]).id)
        assert [one["reference"] for one in window.compare_board()["difference"]["new"]] == ["C1"]

        update = window.draft_board_update()["draft"]
        assert update["changes"][0].startswith("Add C1 from the schematic")
        # C1 is in the corner of the page, so what a DRC says about it there means nothing.
        assert [picture["title"] for picture in update["pictures"]] == ["New parts"]
        assert not [issue for issue in update["new_issues"] if any(name.startswith("C1") for name in issue["items"])]
        assert window.compare_board()["difference"]["new"]  # only a draft so far
        assert window.place_draft(update["draft_id"])["success"]
        assert not window.compare_board()["difference"]["new"]

        drafts.place(drafts.make(schematic, [{"action": "edit_symbol", "reference": "R1", "value": "47k"}]).id)
        assert re.fullmatch(r"Set R1 value to 47k instead of \S+", window.draft_board_update()["draft"]["changes"][0])

        assert R0805 in [one["link"] for one in window.find_other_footprints(["R1"])["found"]]
        assert window.draw_library_footprint(R0805)["picture"].startswith("data:image/svg")
        change = window.draft_other_footprint(["R1"], R0805)
        assert "Give R1 the footprint R_0805_2012Metric instead of R_0603_1608Metric" in change["draft"]["changes"]
        assert [picture["title"] for picture in change["draft"]["pictures"]] == ["Board, front"]
        before = PCBBoard.load(board).get_footprint("R1")
        assert before.name != R0805
        assert window.place_other_footprint(change["schematic_draft"])["success"]
        after = PCBBoard.load(board).get_footprint("R1")
        assert (after.name, after.position, [pad.net for pad in after.pads]) == (R0805, before.position, [pad.net for pad in before.pads])
        assert f'"{R0805}"' in find_design(schematic).root.read_text()
        assert not window.compare_board()["difference"]["changed"]


class TestProblemsOfAnUpdate:
    """KiCad reports each step of an update in a line, and does not mark those that did not work."""

    @staticmethod
    def _said(*lines: str, count: int = 1, incomplete=()):
        return _problems_of_update(
            SimpleNamespace(error_count=0, warning_count=count, report="\n".join([*lines, "", f"Total warnings: {count}, errors: 0."])), incomplete,
        )

    def test_nothing(self):
        assert self._said("Added C1 (footprint 'Capacitor_SMD:C_0402').", count=0) == ([], [])

    def test_what_did_not_work(self):
        problem = "Copper zone on F.Cu at (1 mm, 2 mm) has no pads connected."
        assert self._said("Processing symbol 'U2:Mine:QFN'.", problem, "Add net GND.") == ([problem], [])

    def test_a_footprint_that_is_nowhere(self):
        """Each is named once with all of its parts, however many there are."""
        lines = [f"Cannot add R{number} (footprint 'Mine:R0402' not found)." for number in range(20, 0, -1)]
        assert self._said(*lines, "Cannot update U1 (footprint 'Mine:QFN' not found).", count=21) == ([
            "The footprint Mine:R0402 is in no library, so R1, R2, R3, R4, R5, R6, R7, R8, R9, R10, R11, R12 and 8 more are not added.",
            "The footprint Mine:QFN is in no library, so U1 is not changed to it.",
        ], [])

    def test_pads_without_a_pin(self):
        """A dual amplifier of which only one unit is in the schematic."""
        lines = [f"No net found for component U1 pad {pad} (no pin {pad} in symbol)." for pad in ("7", "4", "10", "5")]
        assert self._said(*lines, "No net found for component J1 pad SH (no pin SH in symbol).", count=5, incomplete=["U1", "U7"]) == (
            ["U1 pads 4, 5, 7, 10 have no pin in the schematic. A unit of U1 may be missing there."],
            ["These pads have no pin in the schematic and get no net: J1.SH."],
        )

    def test_in_another_language(self):
        assert self._said("Footprint 'Mine:QFN' nicht gefunden.", count=2) == (["KiCad reports 2 problems with the update."], [])
