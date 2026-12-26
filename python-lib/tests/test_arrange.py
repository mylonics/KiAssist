"""Tests for placing many parts at once, and for the texts beside them."""

from __future__ import annotations

import math
import shutil
from pathlib import Path

import pytest

from kiassist_utils.cancellation import Cancelled
from kiassist_utils.kicad import arrange as arranging
from kiassist_utils.kicad.arrange import Arrangement, arrange
from kiassist_utils.kicad.board_space import _around
from kiassist_utils.kicad.drafts import drafts
from kiassist_utils.kicad.placement import score
from kiassist_utils.kicad.session import KiCadError
from kiassist_utils.kicad.symbol_items import EditError
from kiassist_utils.kicad_parser.models import Position
from kiassist_utils.kicad_parser.pcb import PCBBoard
from tests.test_board_space import _board, _outline, _part

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    """The first tries are good enough to test with."""
    monkeypatch.setattr(arranging, "_SECONDS", 0.4)
    monkeypatch.setattr(arranging, "_SECONDS_EACH", 0.0)


def _heap(*parts: str, width: float = 40, height: float = 30, more: str = "") -> PCBBoard:
    return _board(_outline(width, height), *parts, more)


def _chip(name: str, *nets: str, kinds: tuple = (), size: tuple = (6, 5)) -> str:
    """A chip with its pads in two rows, and the kinds of its pins."""
    half = (len(nets) + 1) // 2
    pads = ""
    for n, net in enumerate(nets):
        x, y = (-2.5, n - (half - 1) / 2) if n < half else (2.5, len(nets) - 1 - n - (half - 1) / 2)
        kind = kinds[n] if n < len(kinds) else "passive"
        pads += f'(pad "{n + 1}" smd rect (at {x} {y}) (size 1 0.5) (layers "F.Cu") (net "{net}") (pintype "{kind}")) '
    w, h = size[0] / 2, size[1] / 2
    return (
        f'(footprint "lib:{name}" (layer "F.Cu") (at -20 -20) (property "Reference" "{name}") (property "Value" "")'
        f' (fp_rect (start {-w} {-h}) (end {w} {h}) (layer "F.CrtYd")) {pads})'
    )


def _done(board: PCBBoard, found: Arrangement) -> PCBBoard:
    """Return *board* with the parts where they were placed."""
    places = {place.reference: place for place in found.places}
    board.footprints = [
        part.moved(Position(place.x, place.y, place.rotation), part.layer) if (place := places.get(part.reference)) else part
        for part in board.footprints
    ]
    return board


def _boxes(board: PCBBoard) -> dict:
    return {part.reference: _around(part.courtyard[part.side]) for part in board.footprints}


def _gap(a: tuple, b: tuple) -> float:
    return max(a[0] - b[2], b[0] - a[2], a[1] - b[3], b[1] - a[3])


def _pads(board: PCBBoard, name: str) -> dict:
    return {pad.number: (pad.position.x, pad.position.y) for pad in board.get_footprint(name).pads}


SUPPLIED = ("power_in", "passive", "power_in", "passive")


def _usual() -> PCBBoard:
    return _heap(
        _chip("U1", "+3V3", "SDA", "GND", "OUT", kinds=SUPPLIED), _chip("U2", "+3V3", "SDA", "GND", "IN", kinds=SUPPLIED),
        *(_part(f"C{n}", -20, -20 - n, ("+3V3", "GND"), value="100nF") for n in (1, 2)),
        *(_part(f"R{n}", -20, -10 - n, nets) for n, nets in ((1, ("OUT", "IN")), (2, ("SDA", "+3V3")))),
        _part("J1", -20, -5, ("+3V3", "GND", "IN", "OUT"), size=(6, 2), pitch=1.27),
    )


NAMES = ["U1", "U2", "C1", "C2", "R1", "R2", "J1"]


def test_all_parts_are_on_the_board_and_apart():
    before = score(_usual())
    found = arrange(_usual(), NAMES)
    board = _done(_usual(), found)
    boxes = _boxes(board)
    assert sorted(place.reference for place in found.places) == sorted(NAMES) and not found.missing
    assert all(box[0] >= 0.49 and box[1] >= 0.49 and box[2] <= 39.51 and box[3] <= 29.51 for box in boxes.values())
    assert min(_gap(boxes[a], boxes[b]) for a in NAMES for b in NAMES if a < b) >= 0.09
    assert found.spacing >= 1 and score(board).score < before.score


def test_each_capacitor_is_at_the_pin_of_a_chip_of_its_own():
    found = arrange(_usual(), NAMES)
    board = _done(_usual(), found)
    assert {pin for _, pin, _ in found.capacitors} == {"U1.1", "U2.1"}
    for name, pin, far in found.capacitors:
        chip, _, number = pin.partition(".")
        assert far == pytest.approx(math.dist(_pads(board, name)["1"], _pads(board, chip)[number]), abs=0.051) and far < 3


def test_the_large_capacitor_is_for_the_regulator():
    kinds = ("power_in", "power_in", "power_out")
    board = _heap(
        _chip("U1", "+5V", "GND", "+3V3", kinds=kinds), _chip("U2", "+3V3", "A", "GND", "B", kinds=SUPPLIED),
        _part("C1", -9, -9, ("+3V3", "GND"), value="100nF"), _part("C2", -9, -9, ("GND", "+3V3"), value="10uF"),
        _part("C3", -9, -9, ("+5V", "GND"), value="10uF"), _part("C4", -9, -9, ("A", "B"), value="10nF"),
    )
    pins = {name: pin for name, pin, _ in arrange(board, ["U1", "U2", "C1", "C2", "C3", "C4"]).capacitors}
    assert pins == {"C1": "U2.1", "C2": "U1.3", "C3": "U1.1"}


class TestEdges:
    @pytest.mark.parametrize("edge", ["left", "right", "top", "bottom"])
    def test_where_the_user_wants_it(self, edge):
        found = arrange(_usual(), NAMES, {"J1": edge})
        left, top, right, bottom = _boxes(_done(_usual(), found))["J1"]
        assert found.edges == {edge: ["J1"]}
        assert {"left": left, "top": top, "right": 40 - right, "bottom": 30 - bottom}[edge] < 0.8
        assert (bottom - top > right - left) == (edge in ("left", "right"))  # along the edge

    def test_a_connector_goes_to_one_by_itself_and_other_parts_when_asked(self):
        assert list(arrange(_usual(), NAMES).edges.values()) == [["J1"]]
        assert arrange(_usual(), NAMES, {"J1": "inside"}).edges == {}
        assert arrange(_usual(), NAMES, {"J1": "inside", "R1": "any"}).edges.popitem()[1] == ["R1"]

    def test_the_opening_is_on_the_outside(self):
        # The pads are at the top of this one, so its plug comes from below.
        pads = "".join(f'(pad "{n}" smd rect (at {n - 2} -2) (size 0.5 0.5) (layers "F.Cu") (net "N{n}"))' for n in (1, 2, 3))
        plug = (f'(footprint "Connector_USB:USB_C" (layer "F.Cu") (at -9 -9) (property "Reference" "J1")'
                f' (fp_rect (start -3 -2.5) (end 3 2.5) (layer "F.CrtYd")) {pads})')
        for edge, way in (("left", (1, 0)), ("right", (-1, 0)), ("top", (0, 1)), ("bottom", (0, -1))):
            board = _heap(plug)
            board = _done(board, arrange(board, ["J1"], {"J1": edge}))
            left, top, right, bottom = _boxes(board)["J1"]
            x, y = _pads(board, "J1")["2"]
            inwards = x - (left + right) / 2, y - (top + bottom) / 2
            assert inwards == pytest.approx((2 * way[0], 2 * way[1]), abs=0.01), edge

    def test_a_board_that_is_no_rectangle(self):
        corners = ((0, 0), (30, 0), (30, 10), (12, 10), (12, 30), (0, 30), (0, 0))
        lines = "".join(f'(gr_line (start {a} {b}) (end {c} {d}) (layer "Edge.Cuts"))' for (a, b), (c, d) in zip(corners, corners[1:]))

        def board() -> PCBBoard:
            return _board(lines, _part("J1", -9, -9, ("A", "B"), size=(6, 2)), _chip("U1", "A", "B", "C", "D"), _part("R1", -9, -9, ("C", "D")))

        found = arrange(board(), ["J1", "U1", "R1"], {"J1": "right"})
        for left, top, right, bottom in _boxes(_done(board(), found)).values():
            assert left > 0.4 and top > 0.4 and ((right < 29.6 and bottom < 9.6) or (right < 11.6 and bottom < 29.6))
        assert found.edges == {"right": ["J1"]}


class TestWhatStays:
    def test_other_parts_keep_their_places_and_are_connected_to(self):
        fixed = _part("U9", 34, 24, ("SDA", "IN"), size=(6, 6))
        board = _heap(fixed, _part("R1", -20, -20, ("SDA", "IN")), _part("R2", -30, -30, ("SDA", "FAR")))
        found = arrange(board, ["R1"])
        [place] = found.places
        box = _boxes(_done(board, found))["R1"]
        assert place.reference == "R1" and math.dist((place.x, place.y), (34, 24)) < 8
        assert _gap(box, (31, 21, 37, 27)) >= found.spacing - 0.01

    def test_tracks_and_areas_without_parts_are_kept_free(self):
        area = ('(zone (net 0) (net_name "") (layers "F.Cu") (keepout (tracks allowed) (vias allowed) (pads allowed)'
                ' (copperpour allowed) (footprints not_allowed)) (polygon (pts (xy 0 0) (xy 20 0) (xy 20 30) (xy 0 30))))')
        track = '(segment (start 30 0) (end 30 30) (width 0.5) (layer "F.Cu") (net "Z"))'
        board = _heap(_part("R1", -9, -9), _part("R2", -9, -9), more=area + track)
        for left, _, right, _ in _boxes(_done(board, arrange(board, ["R1", "R2"]))).values():
            assert left >= 19.99 and (right <= 29.8 or left >= 30.2)

    def test_a_part_on_the_back_stays_there(self):
        board = _heap(_chip("U1", "A", "B", "C", "D", size=(18, 9)), _part("R1", -9, -9, ("A", "B"), side="B"), width=20, height=11)
        found = arrange(board, ["U1", "R1"])
        assert not found.missing and _done(board, found).get_footprint("R1").side == "B"


class TestRoom:
    def test_less_room_means_less_spacing(self):
        def spacing(width: float) -> float:
            parts = [_part(f"R{n}", -9, -9, (f"N{n}", f"N{n + 1}")) for n in range(1, 13)]
            found = arrange(_heap(*parts, width=width, height=10), [f"R{n}" for n in range(1, 13)])
            assert not found.missing
            return found.spacing

        assert spacing(60) == 2 and spacing(8) < 1

    def test_what_has_no_room_is_named(self):
        board = _heap(_chip("U1", "A", "B", "C", "D", size=(30, 30)), _part("R1", -9, -9), width=12, height=8)
        found = arrange(board, ["U1", "R1"])
        assert found.missing == ["U1"] and [place.reference for place in found.places] == ["R1"]

    def test_a_spacing_that_was_given(self):
        found = arrange(_usual(), ["U1", "U2"], spacing=4)
        boxes = _boxes(_done(_usual(), found))
        assert found.spacing == 4 and _gap(boxes["U1"], boxes["U2"]) >= 3.99

    def test_it_can_be_stopped(self, monkeypatch):
        monkeypatch.setattr(arranging, "is_cancelled", lambda: True)
        with pytest.raises(Cancelled):
            arrange(_usual(), NAMES)

    @pytest.mark.parametrize("board, edges, problem", [
        (_board(_part("R1", 0, 0)), {}, "outline"), (_heap(_part("R1", 0, 0)), {"R1": "north"}, "north"),
        (_heap(_part("R1", 0, 0)), {"R7": "left"}, "R7"),
    ])
    def test_what_cannot_be_done(self, board, edges, problem):
        with pytest.raises(KiCadError, match=problem):
            arrange(board, ["R1"], edges)


@pytest.mark.kicad
class TestInKiCad:
    @pytest.fixture
    def path(self, tmp_path) -> Path:
        shutil.copytree(REFERENCE, tmp_path / "kicad11")
        return tmp_path / "kicad11" / "kicad11.kicad_pcb"

    def test_a_new_outline_and_all_parts(self, path):
        names = {part.reference for part in PCBBoard.load(path).footprints}
        draft = drafts.make(str(path), [
            {"action": "add_outline", "width": 60, "height": 40, "x": 100, "y": 100, "replace": True}, {"action": "arrange", "references": "all"},
        ])
        drafts.place(draft.id)
        board = PCBBoard.load(path)
        assert {part.reference for part in board.footprints} == names and not score(board).outside
        assert draft.sentences[1].startswith("Arrange ") and " mm apart" in draft.sentences[1]
        boxes, front = _boxes(board), {part.reference for part in board.footprints if part.side == "F"}
        assert all(_gap(boxes[a], boxes[b]) >= 0.09 for a in names for b in names if a < b and (a in front) == (b in front))

    def test_without_names_only_what_is_not_placed(self, path):
        with pytest.raises(EditError, match="no outline"):
            drafts.make(str(path), [{"action": "arrange"}])
        # U1 is at the corner of the page, where the parts come from the schematic.
        outline = {"action": "add_outline", "width": 45, "height": 40, "x": 92, "y": 90}
        drafts.place(drafts.make(str(path), [outline]).id)
        before = {part.reference: part.position for part in PCBBoard.load(path).footprints}
        drafts.place(drafts.make(str(path), [{"action": "arrange"}]).id)
        board = PCBBoard.load(path)
        moved = {part.reference for part in board.footprints if math.dist(tuple(part.position)[:2], tuple(before[part.reference])[:2]) > 0.01}
        assert moved == {"U1"} and not score(board).outside
        with pytest.raises(EditError, match='"all"'):
            drafts.make(str(path), [{"action": "arrange"}])

    @pytest.mark.parametrize("change, problem", [
        ({"references": ["R99"]}, "R99"), ({"references": ["R1"], "spacing": -1}, "spacing"), ({"references": ["R1"], "edges": "left"}, "edges"),
    ])
    def test_what_cannot_be_done(self, path, change, problem):
        with pytest.raises(EditError, match=problem):
            drafts.make(str(path), [{"action": "arrange", **change}])

    def test_references_go_off_the_pads(self, path):
        """Two parts are so close that the reference of one is on the other."""
        close = [
            {"action": "move_footprint", "reference": "R1", "x": 150, "y": 125, "rotation": 0},
            {"action": "move_footprint", "reference": "R2", "x": 150, "y": 126.6, "rotation": 0},
        ]
        # It is seen to at once, unless the draft says itself which references go where.
        assert not [issue for issue in drafts.make(str(path), close).new_issues if "ilkscreen" in issue.message]
        drafts.place(drafts.make(str(path), [*close, {"action": "place_references", "references": ["J1"]}]).id)
        draft = drafts.make(str(path), [{"action": "place_references", "references": ["R1", "R2"]}])
        assert draft.sentences == ["Move the references of R1, R2 to free places beside the parts"]
        assert not [issue for issue in draft.new_issues if "ilkscreen" in issue.message]
        assert [issue for issue in draft.fixed_issues if "ilkscreen" in issue.message]
