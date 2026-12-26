"""Edits on boards that people have worked on: with texts turned by hand, footprints from other libraries, many findings."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, Optional

import pytest

from kiassist_utils.kicad.checks import Found, Issue, new_and_fixed_on_board
from kiassist_utils.kicad.drafts import drafts
from kiassist_utils.kicad.schematic_edits import EditError
from kiassist_utils.kicad.text_angles import _with_angles, about_open_board
from kiassist_utils.kicad_parser.pcb import PCBBoard

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"
CLEARANCE, UNCONNECTED, DANGLING_TRACK, DRILL, SILK = 5, 1, 13, 22, 48

# ------------------------------------------------------------- without KiCad


def _issue(kind: int, *items: str, message: str = "Too close", ids=None) -> Issue:
    ids = tuple(ids or (f"id of {item}" for item in items))
    return Issue("error", message, items, ids, 0, 0, key=(kind, frozenset(items)))


def _part(reference: str) -> SimpleNamespace:
    field = SimpleNamespace(text=SimpleNamespace(value=reference))
    return SimpleNamespace(id=f"id of {reference}", kind="FootprintInstance", wrapper=SimpleNamespace(reference_field=field))


class TestFindings:
    @staticmethod
    def _new(before, after, changed=None):
        return [issue.items for issue in new_and_fixed_on_board(before, {}, after, {}, changed=changed)[0]]

    def test_only_what_was_touched_can_be_too_close_now(self):
        """KiCad reports a track between two pads with either of them, and not always with the same one."""
        before = [_issue(CLEARANCE, "C11 pad 1", "track on IN")]
        after = [_issue(CLEARANCE, "C11 pad 2", "track on IN"), _issue(CLEARANCE, "R5 pad 1", "track on IN")]
        assert self._new(before, after, [_part("R5")]) == [("R5 pad 1", "track on IN")]
        assert self._new(before, after, [_part("R51")]) == []
        assert len(self._new(before, after)) == 2  # as when the rules changed

    def test_a_track_loses_its_end_without_being_touched(self):
        after = [_issue(DANGLING_TRACK, "track on IN")]
        assert self._new([], after, [_part("R5")]) == [("track on IN",)]

    def test_when_kicad_stops_counting(self):
        """It lists others of the same kind each time."""
        before, after = Found([_issue(99, "via on GND", ids=["1"])]), Found([_issue(99, "R1 pad 1", ids=["2"]), _issue(99, "R5 pad 1", ids=["3"])])
        assert len(self._new(before, after, [_part("R5")])) == 2
        after.cut_off = {99: "Something"}
        assert self._new(before, after, [_part("R5")]) == [("R5 pad 1",)]
        # And nobody can say then that one which is not listed any more is solved.
        gone = Found([_issue(99, "R5 pad 2", ids=["4"])])
        assert new_and_fixed_on_board(gone, {}, after, {}, changed=[_part("R5")])[1] == []

    def test_the_same_on_each_layer_is_said_once(self):
        after = [_issue(CLEARANCE, "U1 pad 1", "U1 pad 2", ids=[str(n), "x"]) for n in range(4)]
        assert self._new([], after) == [("U1 pad 1", "U1 pad 2")]


def test_angles_in_a_file():
    content = '(gr_text "A" (at 1 2 90) (layer "F.SilkS") (uuid "a")) (gr_text "B" (at 3 4) (uuid "b")) (segment (uuid "c"))'
    assert _with_angles(content, {"a": 90.0, "b": 360.0}) is None
    assert _with_angles(content, {"a": -90.0, "b": 12.5}) == (
        '(gr_text "A" (at 1 2 270) (layer "F.SilkS") (uuid "a")) (gr_text "B" (at 3 4 12.5) (uuid "b")) (segment (uuid "c"))'
    )


# ---------------------------------------------------------------- with KiCad


@pytest.fixture
def board(tmp_path) -> Path:
    shutil.copytree(REFERENCE, tmp_path / "kicad11")
    return tmp_path / "kicad11" / "kicad11.kicad_pcb"


def _angles(content: str) -> Dict[str, float]:
    """Return the angle of each reference and each text on the board."""
    found = re.findall(r'\((?:property "Reference"|gr_text) "([^"]*)"\s*\(at [-\d.]+ [-\d.]+ ?([-\d.]*)\)', content)
    return {name: float(angle or 0) for name, angle in found}


def _turned_by_hand(board: Path, angles: Dict[str, float]) -> None:
    content = board.read_text(encoding="utf-8")
    for name, angle in angles.items():
        content, count = re.subn(rf'(\(property "Reference" "{name}"\s*\(at [-\d.]+ [-\d.]+)(?: [-\d.]+)?\)', rf"\1 {angle:g})", content)
        assert count == 1
    board.write_text(content, encoding="utf-8")


@pytest.mark.kicad
class TestTextAngles:
    """KiCad 11.0 turns the texts of a part to its angle when it gets the part back through the API."""

    OWN = {"R2": 0.0, "J1": 0.0, "Q1": 180.0}

    def test_a_part_keeps_the_angles_of_its_texts(self, board):
        _turned_by_hand(board, self.OWN)
        was = _angles(board.read_text(encoding="utf-8"))
        draft = drafts.make(str(board), [{"action": "lock", "references": ["R2", "Q1"]}, {"action": "move_footprint", "reference": "J1", "dx": 3}])
        drafts.place(draft.id)
        assert _angles(board.read_text(encoding="utf-8")) == was
        assert {after.wrapper.reference_field.text.value for _, after in draft.changes.updated} == {"R2", "Q1", "J1"}
        # In an open board nobody can put it right.
        assert "lays them flat: J1, Q1, R2. With" in about_open_board(draft.changes)

    def test_a_turned_part_takes_its_texts_along(self, board):
        _turned_by_hand(board, self.OWN)
        draft = drafts.make(str(board), [{"action": "move_footprint", "reference": "R2", "rotation": 180}])
        assert _angles(draft.after[board.name].decode())["R2"] == 90

    def test_a_text_on_the_board(self, board):
        texts = [{"action": "add_text", "text": f"T{angle}", "x": 100, "y": 60 + angle / 10, "rotation": angle} for angle in (0, 45, 90)]
        drafts.place(drafts.make(str(board), texts).id)
        content = board.read_text(encoding="utf-8")
        assert {name: angle for name, angle in _angles(content).items() if name.startswith("T")} == {"T0": 0, "T45": 45, "T90": 90}
        # And it still has it after another part of the board was changed.
        drafts.place(drafts.make(str(board), [{"action": "lock", "references": ["R1"]}]).id)
        assert _angles(board.read_text(encoding="utf-8"))["T90"] == 90

    def test_references_go_to_places_where_they_can_be_read(self, board):
        drafts.place(drafts.make(str(board), [
            {"action": "add_outline", "x": 40, "y": 40, "width": 60, "height": 50}, {"action": "arrange", "references": "all"},
        ]).id)
        draft = drafts.make(str(board), [{"action": "place_references"}])
        assert not [str(issue) for issue in draft.new_issues if issue.key[0] == SILK]

    def test_the_reference_of_a_part_that_was_placed_goes_along(self, board):
        """Its place in the library is above the part, where another part or text often is."""
        place = {"action": "move_footprint", "reference": "R1", "x": 60, "y": 60, "rotation": 0}
        free = drafts.make(str(board), [place])
        assert "reference" not in free.sentences[0], free.sentences
        label = {"action": "add_text", "text": "IN", "x": 60, "y": 58.2}
        drafts.place(drafts.make(str(board), [label]).id)
        draft = drafts.make(str(board), [place, {"action": "lock", "references": ["R2"]}])
        assert draft.sentences[0].endswith(". The reference of R1 goes where it can be read"), draft.sentences
        assert not [str(issue) for issue in draft.new_issues if issue.key[0] == SILK]
        # Where somebody asks for a place of their own, it stays there.
        by_hand = drafts.make(str(board), [place, {"action": "place_references", "references": ["R1"]}])
        assert "goes where" not in by_hand.sentences[0]

    def test_a_text_is_named_by_what_it_says(self, board):
        drafts.place(drafts.make(str(board), [{"action": "add_text", "text": "Input 24 V", "x": 60, "y": 60}]).id)
        draft = drafts.make(str(board), [{"action": "add_text", "text": "Fuse", "x": 60, "y": 60.2}])
        named = {name for issue in draft.new_issues for name in issue.items}
        assert {"the text “Input 24 V”", "the text “Fuse”"} <= named, [str(issue) for issue in draft.new_issues]


@pytest.mark.kicad
class TestUpdate:
    """The schematic names a footprint of the same name in another library, as after a project got its own."""

    @pytest.fixture
    def other(self, board) -> Path:
        content = board.read_text(encoding="utf-8")
        assert '"Resistor_SMD:R_0603_1608Metric"' in content
        board.write_text(content.replace('"Resistor_SMD:R_0603_1608Metric"', '"Old:R_0603_1608Metric"'), encoding="utf-8")
        return board

    @staticmethod
    def _library(content: bytes) -> Optional[str]:
        return found[1] if (found := re.search(rb'"(\w+):R_0603_1608Metric"', content)) else None

    def test_it_is_said(self, other):
        draft = drafts.make(str(other), [{"action": "update_from_schematic"}])
        assert any(said.startswith("Exchange the footprints of R1, R2") for said in draft.sentences), draft.sentences
        assert self._library(draft.after[other.name]) == b"Resistor_SMD"

    def test_they_can_stay(self, other):
        draft = drafts.make(str(other), [{"action": "update_from_schematic", "keep_footprints": True}, {"action": "lock", "references": ["R1"]}])
        assert not any("Exchange" in said for said in draft.sentences)
        assert self._library(draft.after[other.name]) == b"Old"


    def test_a_new_part_with_a_footprint_that_only_the_board_has(self, other):
        """The library is not on this computer, as with many designs that somebody else drew."""
        schematic = other.with_suffix(".kicad_sch")
        schematic.write_text(schematic.read_text(encoding="utf-8").replace(
            '"Resistor_SMD:R_0603_1608Metric"', '"Old:R_0603_1608Metric"'), encoding="utf-8")
        drafts.place(drafts.make(str(schematic), [
            {"action": "add_symbol", "lib_id": "Device:R", "name": "a", "near": "U1", "value": "4k7", "footprint": "Old:R_0603_1608Metric"},
            {"action": "connect", "pins": ["a.1"], "net": "+5V"}, {"action": "connect", "pins": ["a.2"], "net": "GND"},
            {"action": "add_symbol", "lib_id": "Device:R", "name": "b", "near": "R1", "value": "1k", "footprint": "Old:R_1206"},
        ]).id)
        before = {part.reference for part in PCBBoard.load(other).footprints}
        draft = drafts.make(str(other), [{"action": "update_from_schematic"}])
        drafts.place(draft.id)
        board = PCBBoard.load(other)
        (new,) = {part.reference for part in board.footprints} - before
        part, model = board.get_footprint(new), board.get_footprint("R1")
        assert part.value == "4k7" and {pad.net for pad in part.pads} == {"+5V", "GND"}
        assert len(part.pads) == len(model.pads) and part.uuid != model.uuid
        assert any(f"{new} has that of R" in said for said in draft.asides), draft.asides
        # What is nowhere is still said.
        assert any("Old:R_1206 is in no library" in said for said in draft.notes), draft.notes
        # The part belongs to its symbol, so nothing is left to do.
        with pytest.raises(EditError, match="leave the design as it is"):
            drafts.make(str(other), [{"action": "update_from_schematic"}])


@pytest.mark.kicad
def test_vias_follow_the_rules_of_the_board(board):
    draft = drafts.make(str(board), [
        {"action": "add_outline", "x": 40, "y": 40, "width": 60, "height": 50}, {"action": "arrange", "references": "all"},
        {"action": "set_minimums", "hole": 0.5, "ring": 0.25}, {"action": "add_zone", "net": "GND", "layers": ["F.Cu", "B.Cu"]},
        {"action": "stitch_vias", "net": "GND"}, {"action": "add_via", "net": "GND", "x": 45, "y": 45},
    ])
    assert "vias of 1 mm, 5 mm apart" in draft.sentences[4]
    vias = [item.wrapper for item in draft.changes.created if item.kind == "Via"]
    assert len(vias) > 10 and {(via.diameter, via.drill_diameter) for via in vias} == {(1_000_000, 500_000)}
    assert not [str(issue) for issue in draft.new_issues if "via" in str(issue)]
