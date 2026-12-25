"""Tracks and parts that are on the board already."""

from __future__ import annotations

import math
import shutil
from pathlib import Path

import pytest

from kiassist_utils.kicad.board_edits import BoardEditor
from kiassist_utils.kicad.drafts import drafts
from kiassist_utils.kicad.session import windowless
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

    def test_moved_parts_are_followed_without_reading_the_board_again(self, board):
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
