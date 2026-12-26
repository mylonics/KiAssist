"""Vias on a grid, texts on the silkscreen, parts that move together or stay."""

from __future__ import annotations

import math
import shutil
from pathlib import Path

import pytest

from kiassist_utils.kicad import stitching
from kiassist_utils.kicad.checks import run_checks
from kiassist_utils.kicad.changeset import take_snapshot
from kiassist_utils.kicad.drafts import drafts
from kiassist_utils.kicad.own_copper import own_copper
from kiassist_utils.kicad.schematic_edits import EditError
from kiassist_utils.kicad.session import windowless
from kiassist_utils.kicad_parser.models import Position
from kiassist_utils.kicad_parser.pcb import PCBBoard, PCBFootprint, PCBPad, PCBTrack, PCBVia

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"

SQUARE = [(0, 0), (10, 0), (10, 10), (0, 10)]


class TestOwnCopper:
    """R1 and C1 are close together, R2 is far away on the same net."""

    PARTS = {"R1": (10, 10), "C1": (14, 10), "R2": (30, 10)}

    def _own(self, tracks, vias=(), parts=("R1", "C1"), angle=0, **pad):
        board = PCBBoard(
            footprints=[
                PCBFootprint(uuid=name, pads=[PCBPad("1", position=Position(x, y, angle), net="A", **{"width": 1, "height": 1, **pad})])
                for name, (x, y) in self.PARTS.items()
            ],
            tracks=[
                PCBTrack(Position(*start), Position(*end), 0.2, layer, "A", f"t{n}") for n, (start, end, layer) in enumerate(tracks)
            ],
            vias=[PCBVia(Position(*at), 0.3, 0.6, net="A", uuid=f"v{n}") for n, at in enumerate(vias)],
        )
        return own_copper(board, set(parts))

    def test_between_two_of_many_on_a_net(self):
        assert self._own([((10, 10), (12, 11), "F.Cu"), ((12, 11), (14, 10), "F.Cu")]) == {"t0", "t1"}

    def test_a_way_on_to_another_part_stays_as_a_whole(self):
        tracks = [((10, 10), (14, 10), "F.Cu"), ((14, 10), (20, 10), "F.Cu"), ((20, 10), (30, 10), "F.Cu")]
        assert self._own(tracks) == set()
        assert self._own(tracks, parts=("R1", "C1", "R2")) == {"t0", "t1", "t2"}

    def test_a_track_that_starts_in_the_middle_of_another_one(self):
        assert self._own([((10, 10), (14, 10), "F.Cu"), ((12, 10), (12, 30), "F.Cu"), ((12, 30), (30, 10), "F.Cu")]) == set()

    def test_through_a_via(self):
        down = [((10, 10), (10, 13), "F.Cu"), ((10, 13), (20, 13), "B.Cu")]
        assert self._own(down, [(10, 13)]) == {"t0", "t1", "v0"}
        assert self._own(down) == {"t0"}  # crosses on another layer, but is not joined there
        assert self._own([*down, ((20, 13), (30, 10), "B.Cu")], [(10, 13)]) == set()
        assert self._own([], [(20, 20)]) == set()  # joins planes, and belongs to nobody

    def test_a_long_pad_that_is_turned(self):
        track = [((10, 10), (12, 6), "F.Cu"), ((12, 6), (30, 7), "F.Cu")]
        assert self._own(track, width=1, height=2) == {"t0", "t1"}
        assert self._own(track, width=1, height=6.2) == self._own(track, width=6.2, height=1, angle=90) == set()
        assert self._own(track, width=6.2, height=1) == {"t0", "t1"}


class TestGrid:
    def test_the_same_room_at_both_ends(self):
        assert stitching._steps(0, 11, 5, 0.6) == [0.5, 5.5, 10.5]
        assert stitching._steps(0, 0.5, 5, 0.6) == []

    def test_only_with_the_whole_ring_in_the_copper(self):
        edges = stitching._edges([SQUARE])
        assert stitching._within(edges, [0.2, 5, 9.8, 12], [5], 0.5) == {(1, 0)}
        assert stitching._within(edges, [5], [0.2, 5, 9.5], 0.5) == {(0, 1), (0, 2)}

    def test_a_hole_that_is_cut_open(self):
        """KiCad writes an area with a hole as one line that goes there and back."""
        ring = [(0, 0), (10, 0), (10, 10), (5, 10), (5, 7), (7, 7), (7, 3), (3, 3), (3, 7), (5, 7), (5, 10), (0, 10)]
        edges = stitching._edges([ring])
        assert ((5, 7), (5, 10)) not in edges
        assert stitching._within(edges, [1, 5, 9], [5, 8.6], 0.5) == {(0, 0), (2, 0), (0, 1), (1, 1), (2, 1)}


@pytest.fixture
def board(tmp_path):
    shutil.copytree(REFERENCE, tmp_path / "kicad11")
    path = tmp_path / "kicad11" / "kicad11.kicad_pcb"
    drafts.place(drafts.make(str(path), [
        {"action": "add_outline", "x": 40, "y": 40, "width": 60, "height": 50}, {"action": "arrange", "references": "all"},
    ]).id)
    return path


AREAS = {"action": "add_zone", "net": "GND", "layers": ["F.Cu", "B.Cu"]}


@pytest.mark.kicad
class TestStitching:
    def test_from_draft_to_undo(self, board):
        was = board.read_bytes()
        draft = drafts.make(str(board), [AREAS, {"action": "stitch_vias", "net": "GND", "spacing": 6, "diameter": 0.8, "drill": 0.4}])
        assert "Join the copper of GND on F.Cu and B.Cu with" in draft.sentences[1]
        assert not [issue for issue in draft.new_issues if issue.severity == "error"], [str(issue) for issue in draft.new_issues]
        drafts.place(draft.id)
        found = PCBBoard.load(board)
        assert len(found.vias) > 20 and {(via.net, via.size, via.drill) for via in found.vias} == {("GND", 0.8, 0.4)}
        for via in found.vias:
            here = via.position.x, via.position.y
            assert all(math.dist(here, (pad.position.x, pad.position.y)) > 0.4 for part in found.footprints for pad in part.pads)
            assert min(math.dist(here, (one.position.x, one.position.y)) for one in found.vias if one is not via) > 5.9

        # A second time finds no room between those that are there.
        with pytest.raises(EditError, match="No via of 0.8 mm fits every 6 mm"):
            drafts.make(str(board), [{"action": "stitch_vias", "net": "GND", "spacing": 6, "diameter": 0.8, "drill": 0.4}])
        drafts.undo(draft.id)
        assert board.read_bytes() == was

    def test_only_a_part_of_the_board(self, board):
        draft = drafts.make(str(board), [AREAS, {"action": "stitch_vias", "net": "GND", "spacing": 2, "x": 45, "y": 45, "width": 10, "height": 10}])
        drafts.place(draft.id)
        vias = PCBBoard.load(board).vias
        assert vias and all(45 < via.position.x < 55 and 45 < via.position.y < 55 for via in vias)

    def test_not_through_a_track_on_another_layer(self, board):
        """The copper of the net keeps clear of tracks only on its own layers."""
        track = {"action": "add_track", "net": "+5V", "layer": "In2.Cu", "width": 4, "points": [[42, 60], [98, 60]]}
        draft = drafts.make(str(board), [
            {"action": "set_copper_layers", "count": 4}, AREAS, track, {"action": "stitch_vias", "net": "GND", "spacing": 3},
        ])
        drafts.place(draft.id)
        vias = PCBBoard.load(board).vias
        assert len(vias) > 50 and all(abs(via.position.y - 60) > 2.3 for via in vias)

    @pytest.mark.parametrize("before, how, message", [
        ([], {}, "copper area on no layer"), ([{**AREAS, "layers": ["F.Cu"]}], {}, "only on F.Cu"),
        ([AREAS], {"spacing": 0.6}, "spacing of at least"), ([AREAS], {"spacing": 0.9}, "larger spacing"),
        ([AREAS], {"x": 5}, "Give x, y, width and height"), ([AREAS], {"diameter": 0.4, "drill": 0.5}, "smaller than the via"),
    ])
    def test_model_is_told_what_is_wrong(self, board, before, how, message):
        with pytest.raises(EditError, match=message):
            drafts.make(str(board), [*before, {"action": "stitch_vias", "net": "GND", **how}])


@pytest.mark.kicad
class TestTexts:
    def test_a_free_place(self, board):
        draft = drafts.make(str(board), [
            {"action": "add_text", "text": "PREAMP REV B"}, {"action": "add_text", "text": "IN", "near": "J1"},
            {"action": "add_text", "text": "BACK", "side": "back", "size": 2}, {"action": "add_text", "text": "Fab", "layer": "F.Fab", "x": 60, "y": 60},
        ])
        # What was wrong before is no news, although KiCad says another place for it each time.
        assert not draft.new_issues and not draft.fixed_issues and not draft.needs_a_look, draft.to_dict()
        drafts.place(draft.id)
        with windowless(board) as kicad:
            texts = {text.value: text for text in kicad.get_board().get_text()}
        assert texts["BACK"].attributes.mirrored and not texts["IN"].attributes.mirrored
        assert texts["BACK"].attributes.size.x == 2_000_000 and texts["Fab"].position.x == 60_000_000

    @pytest.mark.parametrize("how, message", [
        ({"text": " "}, "text is empty"), ({"text": "a", "layer": "Edge.Cuts"}, "no layer 'Edge.Cuts' for texts"),
        ({"text": "a", "layer": "F.Cu"}, "Give x and y for a text on F.Cu"), ({"text": "a", "side": "top"}, "front or back"),
        ({"text": "a" * 200}, "no free place of"), ({"text": "a", "near": "J9"}, "no part 'J9'"),
    ])
    def test_model_is_told_what_is_wrong(self, board, how, message):
        with pytest.raises(EditError, match=message):
            drafts.make(str(board), [{"action": "add_text", **how}])

    def test_layers_by_kicads_names_and_the_users(self, board):
        text = board.read_text(encoding="utf-8")
        for old, new in (('"F.Cu" signal)', '"F.Cu" signal "Top")'), ('"F.Fab" user)', '"F.Fab" user "Assembly")')):
            assert text.count(old) == 1
            text = text.replace(old, new)
        board.write_text(text, encoding="utf-8")
        spots = {"F.Silkscreen": "Silkscreen", "Top": "Top", "assembly": "Assembly", "F.Fab": "Assembly"}
        sentences = drafts.make(str(board), [
            *({"action": "add_text", "text": "A", "layer": layer, "x": 60 + 5 * n, "y": 60} for n, layer in enumerate(spots)),
            {"action": "add_zone", "net": "GND", "layers": ["Top"]}, {"action": "add_zone", "net": "GND", "layers": ["B.Cu"]},
        ]).sentences
        assert all(name in said for name, said in zip(spots.values(), sentences))
        assert "Top" in sentences[4] and "B.Cu" in sentences[5]

    def test_a_finding_names_what_is_printed(self, board):
        part = PCBBoard.load(board).get_footprint("R1").position
        draft = drafts.make(str(board), [{"action": "add_text", "text": "XXXXXXXX", "x": part.x, "y": part.y}])
        said = " ".join(name for issue in draft.new_issues for name in issue.items)
        assert "R1 pad" in said or "of R1" in said

    def test_two_checks_of_one_board_agree(self, board):
        """KiCad says a slightly different place for a text on a line each time, which looked like another finding."""
        drafts.place(drafts.make(str(board), [{"action": "move_footprint", "reference": "R2", **_place(board, "R1", 1.2)}]).id)
        with windowless(board) as kicad:
            document = kicad.get_board()
            snapshot = take_snapshot(document)
            keys = [{issue.key for issue in run_checks(document, snapshot)} for _ in range(2)]
        assert keys[0] == keys[1]
        assert not any("," in name for _, names in keys[0] for name in names)  # a place instead of a name


def _place(board, reference, dy=0.0):
    at = PCBBoard.load(board).get_footprint(reference).position
    return {"x": at.x, "y": at.y + dy}


@pytest.mark.kicad
class TestMovingAndLocking:
    def _positions(self, board):
        return {part.reference: (part.position.x, part.position.y) for part in PCBBoard.load(board).footprints}

    def test_a_group_with_the_tracks_between_its_parts(self, board):
        found = PCBBoard.load(board)
        users = {}
        for part in found.footprints:
            for pad in part.pads:
                if pad.net:
                    users.setdefault(pad.net, {}).setdefault(part.reference, pad)
        net, pads = next((net, pads) for net, pads in sorted(users.items()) if len(pads) == 2)
        one, two = pads
        ends = [f"{name}.{pad.number}" for name, pad in pads.items()]
        drafts.place(drafts.make(str(board), [{"action": "add_track", "points": ends}]).id)
        before, track = self._positions(board), PCBBoard.load(board).tracks[0]

        draft = drafts.make(str(board), [{"action": "move_footprint", "references": [one, two], "dx": 2, "dy": -1.5}])
        assert draft.sentences == [f"Move {one}, {two} by 2 mm right and 1.5 mm up, with 1 track that leads only to them"]
        assert not any("Tracks to other parts" in note for note in draft.notes)
        drafts.place(draft.id)
        after, moved = self._positions(board), PCBBoard.load(board).tracks[0]
        assert {name for name in before if before[name] != after[name]} == {one, two}
        assert after[one] == pytest.approx((before[one][0] + 2, before[one][1] - 1.5))
        assert (moved.start.x, moved.start.y) == pytest.approx((track.start.x + 2, track.start.y - 1.5))

        # Alone, a part leaves the track behind.
        alone = drafts.make(str(board), [{"action": "move_footprint", "reference": one, "dx": 1}])
        assert any("1 track end stayed" in note for note in alone.notes)

    def test_locked_parts_stay(self, board):
        was = board.read_bytes()
        draft = drafts.make(str(board), [{"action": "lock", "references": ["J1", "U1"]}])
        assert draft.sentences == ["Lock J1, U1"] and not draft.needs_a_look
        drafts.place(draft.id)
        places = self._positions(board)
        for change in ({"action": "move_footprint", "reference": "J1", "x": 50, "y": 50}, {"action": "move_footprint", "references": ["J1", "R1"], "dx": 1}):
            with pytest.raises(EditError, match="J1 is locked, so somebody wants it to stay"):
                drafts.make(str(board), [change])
        moved = drafts.make(str(board), [{"action": "arrange", "references": "all", "fixed": ["R1"]}])
        assert not {"J1", "U1", "R1"} & set(moved.sentences[0].partition(" mm apart")[0].replace(",", "").split())
        drafts.place(drafts.make(str(board), [{"action": "lock", "references": "all", "locked": False}]).id)
        assert self._positions(board) == places
        with pytest.raises(EditError, match="not locked already"):
            drafts.make(str(board), [{"action": "lock", "references": ["J1"], "locked": False}])
        assert b"(locked yes)" not in board.read_bytes() or b"(locked yes)" in was

    @pytest.mark.parametrize("how, message", [
        ({"references": ["R1", "R2"], "x": 5}, "moved together, by dx and dy"), ({"reference": "R1", "x": 5, "dx": 1}, "not both"),
        ({"x": 5}, "Say which part"), ({"references": ["R1", "R2"], "dx": "5"}, "dx must be a number"),
        ({"references": ["R1", "R2"], "dx": 0}, "both 0"),
    ])
    def test_model_is_told_what_is_wrong(self, board, how, message):
        with pytest.raises(EditError, match=message):
            drafts.make(str(board), [{"action": "move_footprint", **how}])


@pytest.mark.kicad
def test_a_hole_by_its_diameter(tmp_path):
    shutil.copytree(REFERENCE, tmp_path / "kicad11")
    path = str(tmp_path / "kicad11" / "kicad11.kicad_pcb")
    draft = drafts.make(path, [{"action": "add_mounting_holes", "diameter": 3.2, "positions": [[20, 20]]}])
    assert draft.sentences[0].startswith("Add 1 M3 mounting hole (H1)")
    with pytest.raises(EditError, match=r"no hole of 6 mm. Use one of 2.2 \(M2\)"):
        drafts.make(path, [{"action": "add_mounting_holes", "diameter": 6, "positions": [[20, 20]]}])
