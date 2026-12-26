"""Edits made by the real KiCad 11, without a window.

Skipped when it is not installed.  They use the reference project and their
own settings folder, never the user's.
"""

from __future__ import annotations

import asyncio
import shutil
import zlib
from pathlib import Path
from typing import Any, Dict, List

import pytest

from kiassist_utils.kicad import pictures
from kiassist_utils.kicad.cli import MIN_API_VERSION, find_kicad_cli, run_kicad_cli
from kiassist_utils.kicad.drafts import DraftStore, drafts
from kiassist_utils.kicad.circuit import read_circuit
from kiassist_utils.kicad.editor import find_items
from kiassist_utils.kicad.png import cut_png, png_size
from kiassist_utils.kicad.requirements_check import Requirement, Requirements
from kiassist_utils.kicad.session import KiCadError, windowless
from kiassist_utils.kicad_parser.analyzer import LibraryAnalyzer
from kiassist_utils.kicad_parser.pcb import PCBBoard
from kiassist_utils.kicad_parser.schematic import Schematic
from kiassist_utils.mcp_server import in_process_call

pytestmark = pytest.mark.kicad

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"


def _call(tool: str, **arguments: Any) -> Dict[str, Any]:
    return asyncio.run(in_process_call(tool, arguments))


def _content(folder: Path) -> Dict[str, bytes]:
    return {str(path.relative_to(folder)): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = tmp_path / "kicad11"
    shutil.copytree(REFERENCE, folder)
    return folder


CAPACITOR: List[Dict[str, Any]] = [
    {"action": "add_symbol", "lib_id": "Device:C", "name": "cap", "near": "U1", "value": "100nF",
     "footprint": "Capacitor_SMD:C_0402_1005Metric"},
    {"action": "connect", "pins": ["cap.1"], "net": "+5V"},
    {"action": "connect", "pins": ["cap.2"], "net": "GND"},
]


class TestSchematic:
    def test_from_draft_to_undo(self, project):
        schematic, before = project / "kicad11.kicad_sch", _content(project)
        draft = drafts.make(str(schematic), CAPACITOR)
        assert _content(project) == before  # only a copy was edited

        found = draft.to_dict(pictures=True)
        assert found["nets"] == ["C1.1: +5V (was not connected)", "C1.2: GND (was not connected)"]
        assert not any(issue["severity"] == "error" for issue in found["new_issues"])
        [picture] = found["pictures"]
        assert picture["image"].startswith("data:image/png;base64,") and picture["marks"]

        assert drafts.place(draft.id)["where"] == "file"
        changed = [name for name, content in _content(project).items() if before[name] != content]
        assert changed == ["kicad11.kicad_sch"]
        assert [part.value for part in Schematic.load(schematic).find_symbols(reference="C1")] == ["100nF"]
        assert "C1.1" in [pin.id for pin in read_circuit(schematic).nets["+5V"]]

        drafts.undo(draft.id)
        assert _content(project) == before
        with pytest.raises(KiCadError, match="not in the design"):
            drafts.undo(draft.id)

    def test_a_draft_that_breaks_a_requirement_says_so(self, project):
        kept = Requirements(project)
        kept.add(Requirement("No 100nF capacitors, please", "part_absent", part="100nF"))
        kept.add(Requirement("There is an LED", "part_present", part="no such part"))
        warnings = drafts.make(str(project / "kicad11.kicad_sch"), CAPACITOR).warnings()
        assert any("No 100nF capacitors, please" in warning for warning in warnings)
        assert not any("There is an LED" in warning for warning in warnings)  # it was so before

    def test_user_leaves_a_change_out(self, project):
        schematic = project / "kicad11.kicad_sch"
        value = {"action": "edit_symbol", "reference": "R1", "value": "22k"}
        draft = drafts.make(str(schematic), [value, *CAPACITOR])
        smaller = drafts.without(draft.id, [0])
        assert smaller.left_out == [draft.sentences[0]] and smaller.sentences == draft.sentences[1:]
        assert drafts.before_pictures(smaller.id)[0].to_dict()["view"] == smaller.to_dict(pictures=True)["pictures"][0]["view"]
        drafts.replace(draft.id, smaller.id)
        answer = drafts.place(draft.id)  # the id that the assistant knows
        assert answer["left_out"] == smaller.left_out
        parts = {part.reference: part.value for part in Schematic.load(schematic).symbols}
        assert parts["R1"] == "10k" and parts["C1"] == "100nF"

    def test_undo_after_a_restart(self, project):
        schematic, before = project / "kicad11.kicad_sch", _content(project)
        draft = drafts.make(str(schematic), [{"action": "edit_symbol", "reference": "R1", "value": "22k"}, *CAPACITOR])
        drafts.place(draft.id)
        later = DraftStore()
        found = later.get(draft.id)
        assert found.to_dict(pictures=True) == draft.to_dict(pictures=True)
        assert [item.content for item in found.changes.created] == [item.content for item in draft.changes.created]
        assert later.before_pictures(draft.id)[0].title == draft.pictures[0].title
        later.undo(draft.id)
        assert _content(project) == before
        assert DraftStore().get(draft.id).state == "undone"

    def test_comments_say_what_they_are_about(self, project):
        draft = drafts.make(str(project / "kicad11.kicad_sch"), CAPACITOR)
        [picture] = draft.to_dict(pictures=True)["pictures"]
        mark = next(mark for mark in picture["marks"] if mark["kind"] == "added")
        text = drafts.describe_comments(draft.id, [
            {"title": picture["title"], "x": mark["x"], "y": mark["y"], "text": "too close"},
            {"title": picture["title"], "x": 1, "y": 1, "text": "add a title"},
        ])
        first, second = text.splitlines()
        assert "C1" in first and first.endswith(": too close") and "near" not in second

    def test_only_the_named_nets_may_change(self, project):
        schematic = str(project / "kicad11.kicad_sch")
        with pytest.raises(KiCadError, match=r"nets that are not in nets: C1\.2 from not connected to GND"):
            drafts.make(schematic, CAPACITOR, ["+5V"])
        assert drafts.make(schematic, CAPACITOR, ["+5V", "GND"]).to_dict()["only_nets"] == ["+5V", "GND"]
        with pytest.raises(KiCadError, match=r"R1\."):
            drafts.make(schematic, [{"action": "remove", "references": ["R1"]}], [])
        assert drafts.make(schematic, [{"action": "edit_symbol", "reference": "R1", "value": "22k"}], [])

    def test_changes_that_need_each_other(self, project):
        draft = drafts.make(str(project / "kicad11.kicad_sch"), CAPACITOR)
        with pytest.raises(KiCadError, match="do not work without"):
            drafts.without(draft.id, [0])  # the part that the next change connects
        with pytest.raises(KiCadError, match="Nothing would be left"):
            drafts.without(draft.id, range(len(CAPACITOR)))

    def test_short_circuit_is_reported(self, project):
        draft = drafts.make(str(project / "kicad11.kicad_sch"), [{"action": "connect", "pins": ["R1.2", "J1.1"]}])
        assert any("+5V" in note and "GND" in note and "one net now" in note for note in draft.warnings())

    def test_draft_of_an_older_design_is_refused(self, project):
        schematic = project / "kicad11.kicad_sch"
        draft = drafts.make(str(schematic), [{"action": "edit_symbol", "reference": "R1", "value": "22k"}])
        schematic.write_bytes(schematic.read_bytes() + b"\n")
        before = _content(project)
        with pytest.raises(KiCadError, match="changed in the meantime"):
            drafts.place(draft.id)
        assert _content(project) == before

    @pytest.mark.parametrize("change, message", [
        ({"action": "edit_symbol", "reference": "R99", "value": "1k"}, "There is no part 'R99'"),
        ({"action": "connect", "pins": ["U1.99"], "net": "GND"}, "has no pin '99'"),
        ({"action": "add_symbol", "lib_id": "Device:Nope", "x": 50, "y": 50}, "Change 1"),
        ({"action": "explode"}, "There is no action 'explode'"),
        ({"action": "edit_symbol", "reference": "R1", "value": "10k"}, "as it is"),
    ])
    def test_model_is_told_what_is_wrong(self, project, change, message):
        with pytest.raises(KiCadError, match=message):
            drafts.make(str(project / "kicad11.kicad_sch"), [change])

    def test_what_needs_a_look(self, project):
        path = str(project / "kicad11.kicad_sch")
        value = [{"action": "edit_symbol", "reference": "R1", "value": "2k2"}]
        assert not drafts.make(path, value).needs_a_look
        assert drafts.make(path, CAPACITOR).needs_a_look  # nobody said which nets
        named = drafts.make(path, CAPACITOR, ["+5V", "GND"])
        assert named.needs_a_look == bool(named.warnings() or named.new_issues or named.hard_to_read)
        assert drafts.make(path, CAPACITOR[:1], []).needs_a_look  # its pins are not connected

    def test_what_is_hard_to_read_is_said(self, project):
        same_place = [
            {"action": "add_symbol", "lib_id": "Device:R", "name": name, "x": 100, "y": 100, "value": "1k"}
            for name in ("one", "two")
        ]
        found = drafts.make(str(project / "kicad11.kicad_sch"), same_place).to_dict()["hard_to_read"]
        assert any(line.startswith("Symbols overlap") for line in found)

    def test_a_ready_circuit(self, project):
        path = str(project / "kicad11.kicad_sch")
        filter_ = {"action": "add_ready", "block": "rc-low-pass", "parameters": {"cutoff": "2kHz"}, "ports": {"IN": "RAW"}}
        answer = _call("kicad_draft", path=path, changes=[filter_])
        assert answer["status"] == "ok", answer
        draft = answer["data"]
        assert set(draft["only_nets"]) == {"RAW", "OUT", "GND"} and draft["hard_to_read"] == []
        assert any("Calculated" in line for line in draft["about"])
        drafts.place(draft["draft_id"])
        assert '"RAW"' in (project / "kicad11.kicad_sch").read_text()

    def test_ready_circuits_go_with_other_changes(self, project):
        path = str(project / "kicad11.kicad_sch")
        led = {"action": "add_ready", "block": "led-indicator", "ports": {"IN": "+5V"}}
        divider = {"action": "add_ready", "block": "resistor-divider"}
        answer = _call("kicad_draft", path=path, changes=[led, divider, {"action": "edit_symbol", "reference": "R1", "value": "2k2"}])
        assert answer["status"] == "ok", answer
        assert answer["data"]["only_nets"] is None and any(line.startswith("led-indicator: ") for line in answer["data"]["about"])
        wrong = _call("kicad_draft", path=path, changes=[led, {"action": "edit_symbol", "reference": "R99", "value": "2k2"}])
        assert wrong["message"].startswith("Change 2 (edit_symbol): There is no part 'R99'")
        wrong = _call("kicad_draft", path=path, changes=[{**led, "parameters": {"colour": "red"}}])
        assert wrong["message"].startswith("Change 1 (add_ready): led-indicator has no parameter 'colour'. Its parameters are")

    def test_one_change_for_many_parts(self, project):
        path = str(project / "kicad11.kicad_sch")
        draft = drafts.make(path, [{"action": "edit_symbol", "references": ["R1", "R2"], "footprint": "Resistor_SMD:R_0402_1005Metric"}], [])
        assert draft.sentences == ["Set R1 and R2 (2 parts): footprint to Resistor_SMD:R_0402_1005Metric"]
        assert len(draft.changes.updated) == 2
        listed = drafts.make(path, [{"action": "edit_symbol", "reference": ["R1", "R2"], "footprint": "Resistor_SMD:R_0402_1005Metric"}], [])
        assert listed.sentences == draft.sentences
        for wrong in ({}, {"reference": "R1", "references": ["R2"]}, {"references": "R1"}, {"references": ["R1", "R2"], "new_reference": "R9"}):
            with pytest.raises(KiCadError, match="Change 1"):
                drafts.make(path, [{"action": "edit_symbol", "value": "1k", **wrong}])

    def test_a_power_symbol_is_removed_by_what_erc_calls_it(self, project):
        path = str(project / "kicad11.kicad_sch")
        lonely = drafts.make(path, [{"action": "add_symbol", "lib_id": "power:GND", "x": 200, "y": 150}])
        [issue] = [issue for issue in lonely.new_issues if "not connected" in issue.message]
        drafts.place(lonely.id)
        draft = drafts.make(path, [{"action": "remove", "ids": list(issue.ids)}])
        assert len(draft.changes.removed) == 1 and not draft.new_issues

    def test_no_wire_is_tried_on_top_of_another(self, project):
        """The two became one wire, and the trial could not be taken back."""
        resistor = {"action": "add_symbol", "lib_id": "Device:R", "value": "1k"}
        draft = drafts.make(str(project / "kicad11.kicad_sch"), [
            {**resistor, "name": "a", "x": 180.34, "y": 100.33},
            {**resistor, "name": "b", "x": 200.66, "y": 100.33},
            {**resistor, "name": "c", "x": 190.5, "y": 107.95},
            {"action": "add_wire", "points": ["c.1", [195.58, 104.14]]},  # on the shortest way from a.2 to b.2
            {"action": "connect", "pins": ["a.2", "b.2"]},
        ])
        assert len({net for _, net in draft.nets.values()}) == 1 and len(draft.nets) == 2


class TestBoard:
    def test_from_draft_to_undo(self, project):
        board, before = project / "kicad11.kicad_pcb", _content(project)
        draft = drafts.make(str(board), [
            {"action": "move_footprint", "reference": "U1", "x": 140, "y": 110, "rotation": 90, "side": "back"},
        ])
        drafts.place(draft.id)
        part = PCBBoard.load(board).get_footprint("U1")
        assert (part.position.x, part.position.y, part.layer) == (140, 110, "B.Cu")
        drafts.undo(draft.id)
        assert _content(project) == before

    def test_update_from_schematic(self, project):
        drafts.place(drafts.make(str(project / "kicad11.kicad_sch"), CAPACITOR).id)
        board = project / "kicad11.kicad_pcb"
        draft = drafts.make(str(board), [{"action": "update_from_schematic"}])
        assert draft.summary.startswith("Add C1 from the schematic")
        drafts.place(draft.id)
        assert {pad.net for pad in PCBBoard.load(board).get_footprint("C1").pads} == {"+5V", "GND"}

    def test_making_a_board(self, project):
        board, before = project / "kicad11.kicad_pcb", _content(project)
        draft = drafts.make(str(board), [
            {"action": "add_outline", "width": 80, "height": 60, "corner_radius": 2, "replace": True},
            {"action": "add_mounting_holes", "screw": "M3"},
            {"action": "add_zone", "net": "GND", "layers": ["B.Cu"]},
        ])
        drafts.place(draft.id)
        text = board.read_text()
        assert text.count("MountingHole") >= 4
        assert "filled_polygon" in text  # a new zone is filled in the same draft
        drafts.undo(draft.id)
        assert _content(project) == before

    def test_check_compares_with_the_schematic(self, project):
        board = project / "kicad11.kicad_pcb"
        codes = {kind["code"] for kind in _call("pcb_run_drc", path=str(board))["data"]["kinds"]}
        assert "missing_footprint" not in codes
        drafts.place(drafts.make(str(project / "kicad11.kicad_sch"), CAPACITOR).id)
        codes = {kind["code"] for kind in _call("pcb_run_drc", path=str(board))["data"]["kinds"]}
        assert "missing_footprint" in codes


def _ink(png: bytes) -> tuple:
    """Return the area of a picture from ``cut_png`` that is not empty: left, top, right, bottom."""
    width, height = png_size(png)
    data = zlib.decompress(png[png.index(b"IDAT") + 4:png.index(b"IEND") - 8])
    size = len(data) // height
    channels = (size - 1) // width
    rows = [data[y * size + 1:(y + 1) * size] for y in range(height)]
    empty = rows[0][:channels]
    drawn = [y for y, row in enumerate(rows) if row != empty * width]
    across = [x for x in range(width) if any(rows[y][x * channels:(x + 1) * channels] != empty for y in drawn)]
    return across[0], drawn[0], across[-1], drawn[-1]


class TestFinding:
    def test_parts_and_nets(self, project):
        with windowless(project / "kicad11.kicad_sch") as kicad:
            _view, sheet, items, seen = find_items(kicad.get_schematic(), {"R1", "R99"}, set(), ["+5V", "nope"])
            assert sheet == "/" and seen == {"R1", "+5V"} and len(items) > 1
        with windowless(project / "kicad11.kicad_pcb") as kicad:
            _view, sheet, items, seen = find_items(kicad.get_board(), {"R1"}, set(), ["gnd"])
            assert sheet == "" and "R1" in seen and items


class TestPictures:
    def test_a_design_and_a_part_of_it(self, project):
        sheet = _call("kicad_picture", path=str(project / "kicad11.kicad_sch"))["data"]
        assert sheet["shows"] == "/" and sheet["images"][0].startswith("data:image/png;base64,")
        part = _call("kicad_picture", path=str(project / "kicad11.kicad_pcb"), references=["U1"])["data"]
        assert part["shows"] == "Board, front" and len(part["images"][0]) < len(sheet["images"][0])
        assert "R99" in _call("kicad_picture", path=str(project / "kicad11.kicad_sch"), references=["R99"])["message"]

    def test_a_sheet_looks_as_kicad_draws_it(self, project):
        """It is drawn through a PDF, which is faster.  Marks are at places in KiCad's own picture."""
        sheet = project / "kicad11.kicad_sch"
        ours = pictures.sheet_png(sheet, "1", 200)
        theirs = pictures._export(["sch", "export", "png", "--dpi", "200", "--pages", "1"], sheet)
        assert all(abs(a - b) <= 1 for a, b in zip(png_size(ours), png_size(theirs)))
        # Inside the frame, where the parts are.
        area = (200, 200, png_size(ours)[0] - 200, png_size(ours)[1] // 2)
        assert all(abs(a - b) <= 2 for a, b in zip(_ink(cut_png(ours, area)), _ink(cut_png(theirs, area))))

    def test_a_draft(self, project):
        draft = drafts.make(str(project / "kicad11.kicad_sch"), CAPACITOR)
        assert len(_call("kicad_picture", draft_id=draft.id)["data"]["images"]) == 1


class TestLibraries:
    def test_new_library_is_one_that_kicad_loads(self, tmp_path):
        """Every save is checked by KiCad, so success means that it loads."""
        path = str(tmp_path / "mine.kicad_sym")
        pins = [{"number": "1", "name": "IN", "type": "power_in"}, {"number": "2-3", "name": "OUT", "type": "power_out"}]
        assert _call("symbol_lib_create_symbol", path=path, name="REG", pins=pins)["status"] == "ok"
        more = [{"number": str(n), "name": f"IO{n}", "type": "bidirectional"} for n in range(4, 14)]
        assert _call("symbol_lib_modify_symbol", path=path, name="REG", add_pins=more, remove_pins=["3"])["status"] == "ok"

    def test_new_footprint_is_one_that_kicad_loads(self, tmp_path):
        path = str(tmp_path / "mine.pretty" / "SO4.kicad_mod")
        pads = [
            {"numbers": "1-2", "x": -2, "y": -0.6, "pitch_y": 1.2, "width": 1, "height": 0.5},
            {"numbers": "3-4", "x": 2, "y": 0.6, "pitch_y": -1.2, "width": 1.2, "height": 0.8, "drill": 0.4},
        ]
        assert _call("footprint_create", path=path, name="SO4", pads=pads, body=[3, 2.4])["status"] == "ok"
        change = [{"numbers": "1-2", "outside": 0.3, "shape": "rect"}]
        assert _call("footprint_modify", path=path, pads=change, body=[3.2, 2.6])["status"] == "ok"

    def test_change_that_kicad_cannot_load_is_refused(self, tmp_path):
        path = tmp_path / "broken.kicad_mod"
        path.write_text('(footprint "X" (version 20241229) (generator "x") (layer "F.Cu") (pad "1" magic rect (at 0 0) (size 1 1)))')
        before = path.read_bytes()
        result = _call("footprint_modify", path=str(path), tags="more")
        assert result["status"] == "error" and path.read_bytes() == before

    def test_library_with_pin_ids_is_repaired(self, tmp_path):
        """An earlier KiAssist added ids to pins, and KiCad could not load the library any more."""
        path = tmp_path / "broken.kicad_sym"
        path.write_text(
            '(kicad_symbol_lib (version 20231120) (generator "kicad_symbol_editor") (symbol "X" (in_bom yes) (on_board yes)'
            ' (property "Reference" "U" (at 0 0 0)) (property "Value" "X" (at 0 0 0)) (symbol "X_1_1"'
            ' (pin input line (at 0 0 0) (length 2.54) (uuid "0b1f7a52-0000-4000-8000-000000000001")'
            ' (name "A") (number "1")))))'
        )
        from kiassist_utils.kicad.libraries import check_library

        with pytest.raises(KiCadError, match="cannot load"):
            check_library(path, path)
        fixed = tmp_path / "fixed.kicad_sym"
        assert LibraryAnalyzer().fix_symbol_library(path, fixed) > 0
        check_library(fixed, path)


def test_new_project(tmp_path):
    made = _call("project_create", directory=str(tmp_path), name="fresh")
    assert made["status"] == "ok", made
    assert Schematic.load(made["data"]["sch_path"]).symbols == []
    assert PCBBoard.load(made["data"]["pcb_path"]).layers == ["F.Cu", "B.Cu"]


def test_a_kicad_that_was_never_opened_stays_that_way(tmp_path, monkeypatch):
    home = tmp_path / "settings"
    home.mkdir()
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(home))
    with windowless() as kicad:
        assert str(kicad.get_version())
    kicad_cli = find_kicad_cli(MIN_API_VERSION)
    assert run_kicad_cli(kicad_cli.path, ["version"])[0] == 0
    assert list(home.iterdir()) == []


def test_parts_are_there_before_the_user_opened_the_symbol_editor(project, tmp_path, monkeypatch):
    """KiCad writes its library tables only then, and knows no part until it did."""
    settings = tmp_path / "settings" / ".".join(map(str, find_kicad_cli(MIN_API_VERSION).version[:2]))
    settings.mkdir(parents=True)
    (settings / "kicad_common.json").write_text("{}")
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(settings.parent))
    draft = drafts.make(str(project / "kicad11.kicad_sch"), CAPACITOR)
    assert not [issue for issue in draft.new_issues if "librar" in issue.message.lower()]
    assert [path.name for path in settings.iterdir()] == ["kicad_common.json"]
