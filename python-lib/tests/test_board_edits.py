"""Tracks and parts that are on the board already."""

from __future__ import annotations

import math
import shutil
from pathlib import Path

import pytest

from kiassist_utils.kicad import board_edits, drafts as drafts_module
from kiassist_utils.kicad.board_edits import BoardEditor
from kiassist_utils.kicad.drafts import drafts
from kiassist_utils.kicad.session import KiCadError, windowless
from kiassist_utils.kicad.symbol_items import EditError
from kiassist_utils.kicad_parser.pcb import PCBBoard

pytestmark = pytest.mark.kicad

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"


@pytest.fixture
def board(tmp_path) -> Path:
    """The reference project, with two tracks and a via for +5V."""
    folder = tmp_path / "kicad11"
    shutil.copytree(REFERENCE, folder)
    path = folder / "kicad11.kicad_pcb"
    drafts.place(drafts.make(str(path), [
        {"action": "add_track", "net": "+5V", "points": [[140, 120], [150, 120], [150, 130]], "width": 0.2},
        {"action": "add_via", "net": "+5V", "x": 150, "y": 130},
        {"action": "add_track", "net": "GND", "points": [[140, 140], [150, 140]], "width": 0.2},
    ]).id)
    return path


def _change(path: Path, *changes) -> str:
    draft = drafts.make(str(path), list(changes))
    drafts.place(draft.id)
    return draft.sentences[0]


def _widths(path: Path, net: str) -> list:
    return [track.width for track in PCBBoard.load(path).tracks if track.net == net]


class TestTracks:
    def test_a_net_gets_wider_tracks(self, board):
        said = _change(board, {"action": "set_track_width", "nets": ["+5V"], "width": 0.8})
        assert said == "Make 2 tracks of +5V 0.8 mm wide instead of 0.2 mm"
        assert _widths(board, "+5V") == [0.8, 0.8] and _widths(board, "GND") == [0.2]

    def test_the_tracks_of_a_net_go(self, board):
        said = _change(board, {"action": "remove", "tracks_of": ["+5V"]})
        assert said == "Remove the 3 tracks and vias of +5V"
        assert not _widths(board, "+5V") and _widths(board, "GND") == [0.2]
        assert "(via" not in board.read_text(encoding="utf-8")

    @pytest.mark.parametrize("change, message", [
        ({"action": "set_track_width", "nets": ["+5V"], "width": 0.2}, "0.2 mm wide already"),
        ({"action": "set_track_width", "width": 0.5}, "Say which tracks"),
        ({"action": "set_track_width", "ids": ["x"], "width": 0.5}, "no track with id x"),
        ({"action": "set_track_width", "nets": ["+5V"], "width": "wide"}, "number of millimetres"),
        ({"action": "remove", "tracks_of": "+5V"}, "as a list"),
        ({"action": "remove"}, "or tracks_of with nets"),
    ])
    def test_what_does_not_work(self, board, change, message):
        with pytest.raises(EditError, match=message):
            drafts.make(str(board), [change])


class TestManyMoves:
    def test_the_outline_is_checked_when_all_parts_are_in_their_place(self, board):
        outline = {"action": "add_outline", "x": 80, "y": 75, "width": 60, "height": 50}
        inside = {"action": "move_footprint", "reference": "U1", "x": 110, "y": 100}
        assert "Not completely inside the outline: U1." in drafts.make(str(board), [outline]).notes
        assert not any("outline" in note for note in drafts.make(str(board), [outline, inside]).notes)

    def test_moved_parts_are_followed_without_reading_the_board_again(self, board, monkeypatch):
        # The references are seen to when all parts are in their place.
        monkeypatch.setattr(board_edits, "place_references", lambda *_args, **_more: ([], []))
        with windowless(board) as kicad:
            editor = BoardEditor(kicad.get_board())
            known = editor._board_now()
            editor.run([
                {"action": "move_footprint", "reference": "R1", "x": 100, "y": 90, "rotation": 30},
                {"action": "move_footprint", "reference": "U1", "x": 120, "y": 90, "side": "back"},
                {"action": "move_footprint", "reference": "R2", "x": 130, "y": 95, "rotation": 90, "side": "back"},
            ])
            assert editor._board_now() is known
            _same_places(known, PCBBoard.from_text(editor._board.get_as_string()))
            editor.run([{"action": "add_via", "net": "GND", "x": 10, "y": 10}])
            assert len(editor._board_now().vias) == len(known.vias) + 1


def _same_places(followed: PCBBoard, read: PCBBoard) -> None:
    others = {part.uuid: part for part in read.footprints}
    for part in followed.footprints:
        other = others[part.uuid]
        assert part.layer == other.layer and part.position.angle % 360 == other.position.angle % 360
        for one, two in zip(part.pads, other.pads):
            assert one.number == two.number and one.position.angle % 360 == two.position.angle % 360
            assert (one.position.x, one.position.y) == pytest.approx((two.position.x, two.position.y), abs=1e-4)
        assert part.courtyard.keys() == other.courtyard.keys()
        for side, paths in part.courtyard.items():
            # A closed line can start at any of its corners.
            here, there = (sorted(point for path in area for point in path[:-1]) for area in (paths, other.courtyard[side]))
            assert len(here) == len(there)
            assert all(math.dist(point, min(there, key=lambda one: math.dist(one, point))) < 1e-3 for point in here)


def test_an_exchanged_part_keeps_its_place(board):
    before = PCBBoard.load(board).get_footprint("R2").position
    drafts.place(drafts.make(str(board.with_suffix(".kicad_sch")), [
        {"action": "replace_symbol", "reference": "R2", "lib_id": "Device:R_US"},
    ]).id)
    draft = drafts.make(str(board), [{"action": "update_from_schematic"}])
    assert not any("corner of the page" in note for note in draft.notes)
    drafts.place(draft.id)
    after = PCBBoard.load(board)
    assert after.get_footprint("R2").position == before
    assert len(after.footprints) == len(PCBBoard.load(REFERENCE / "kicad11.kicad_pcb").footprints)


CAPACITOR = [
    {"action": "add_symbol", "lib_id": "Device:C", "name": "cap", "near": "U1", "value": "100nF",
     "footprint": "Capacitor_SMD:C_0603_1608Metric"},
    {"action": "connect", "pins": ["cap.1"], "net": "+5V"}, {"action": "connect", "pins": ["cap.2"], "net": "GND"},
]
UPDATE = {"action": "update_from_schematic"}


class TestUpdateWithMore:
    @pytest.fixture
    def newer(self, board) -> Path:
        """The board, with a capacitor that is only in the schematic."""
        drafts.place(drafts.make(str(board.with_suffix(".kicad_sch")), CAPACITOR).id)
        return board

    def test_a_new_part_is_placed_in_the_same_draft(self, newer):
        alone = drafts.make(str(newer), [UPDATE])
        assert any("corner of the page" in note for note in alone.notes) and len(alone.waiting) == 1
        draft = drafts.make(str(newer), [UPDATE, {"action": "move_footprint", "reference": "C1", "near": "U1.8"}])
        assert draft.sentences[0] == "Add C1 from the schematic" and draft.sentences[-1].startswith("Move C1")
        assert not draft.waiting and not any("corner of the page" in note for note in draft.notes)
        assert len(draft.pictures) == 1 and not draft.to_dict()["can_skip"]
        # What is not routed yet is no mistake, and no other placement of the part is there to compare with.
        assert "2 connections of the new parts are not routed yet." in draft.notes
        assert not [issue for issue in draft.new_issues if issue.message.startswith("Missing connection")]
        assert len(draft.about) == 1 and draft.about[0].startswith("The connections are ")
        before = newer.read_bytes()
        drafts.place(draft.id)
        parts = {part.reference: part.position for part in PCBBoard.load(newer).footprints}
        assert math.dist((parts["C1"].x, parts["C1"].y), (parts["U1"].x, parts["U1"].y)) < 15
        restarted = drafts_module.DraftStore()
        assert not restarted.get(draft.id).waiting and len(restarted.before_pictures(draft.id)) == 1
        drafts.undo(draft.id)
        assert newer.read_bytes() == before

    def test_parts_that_nobody_placed_are_named(self, newer):
        drafts.place(drafts.make(str(newer.with_suffix(".kicad_sch")), CAPACITOR).id)
        draft = drafts.make(str(newer), [UPDATE, {"action": "move_footprint", "reference": "C2", "near": "U1.8"}])
        assert draft.notes[0].startswith("C1 is still at the corner of the page.") and len(draft.pictures) == 2
        drafts.place(draft.id)
        restarted = drafts_module.DraftStore()
        assert len(restarted.get(draft.id).waiting) == 1 and len(restarted.before_pictures(draft.id)) == 2

    def test_an_update_that_changes_nothing_is_not_mentioned(self, board):
        draft = drafts.make(str(board), [UPDATE, {"action": "set_track_width", "nets": ["+5V"], "width": 0.8}])
        assert draft.sentences == ["Make 2 tracks of +5V 0.8 mm wide instead of 0.2 mm"]

    @pytest.mark.parametrize("changes, message", [
        ([{"action": "move_footprint", "reference": "U1", "x": 1, "y": 1}, UPDATE], "has to be the first change"),
        ([UPDATE, UPDATE], "only once"),
        ([UPDATE, {"action": "move_footprint", "reference": "C9", "x": 1, "y": 1}], r"Change 2 \(move_footprint\): There is no part 'C9'"),
    ])
    def test_what_is_wrong(self, board, changes, message):
        with pytest.raises(KiCadError, match=message):
            drafts.make(str(board), changes)

    def test_while_the_board_is_open(self, newer, monkeypatch):
        """KiCad makes the update there itself, so the rest has to wait."""
        both = [UPDATE, {"action": "move_footprint", "reference": "C1", "near": "U1.8"}]
        made_before = drafts.make(str(newer), both)
        monkeypatch.setattr(drafts_module, "editor_of", lambda design: object())
        draft = drafts.make(str(newer), both)
        assert not any("Move" in said for said in draft.sentences) and len(draft.edits) == 1
        assert draft.notes[-1].startswith("The board is open in KiCad") and draft.needs_a_look
        with pytest.raises(KiCadError, match="opened in KiCad since this draft"):
            drafts.place(made_before.id)


def test_a_board_without_an_outline_has_no_new_error(board):
    """KiCad reports it in the middle of the parts, which is another place once one of them moves."""
    assert "gr_" not in board.read_text(encoding="utf-8")
    move = drafts.make(str(board), [{"action": "move_footprint", "reference": "U1", "x": 170, "y": 150}])
    assert move.issue_count and not [issue for issue in move.new_issues + move.fixed_issues if "outline" in issue.message]
