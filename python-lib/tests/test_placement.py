"""The score of a placement."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from kiassist_utils.kicad.drafts import drafts
from kiassist_utils.kicad.placement import Placement, compare_placements, placement_of, score
from kiassist_utils.kicad_parser.models import Position
from kiassist_utils.kicad_parser.pcb import PCBBoard, PCBFootprint, PCBPad

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"


def _part(name: str, *pads: tuple, side: str = "F.Cu", kind: str = "smd") -> PCBFootprint:
    return PCBFootprint(reference=name, layer=side, position=Position(pads[0][1], pads[0][2]), pads=[
        PCBPad(number=str(number), type=kind, net=net, position=Position(x, y)) for number, (net, x, y) in enumerate(pads, 1)
    ])


def _score(*parts: PCBFootprint, **more) -> Placement:
    return score(PCBBoard(footprints=list(parts), **more))


def test_joins_the_pads_in_the_shortest_way():
    found = _score(_part("R1", ("A", 0, 0)), _part("R2", ("A", 10, 0)), _part("R3", ("A", 10, 5)), _part("R4", ("GND", 0, 0)), _part("R5", ("GND", 9, 9)))
    assert (found.length_mm, found.connections, found.crossings, found.left_out) == (15, 2, 0, ["GND"])
    assert [(str(line.a), str(line.b)) for line in found.longest] == [("R1.1", "R2.1"), ("R2.1", "R3.1")]


def test_nets_with_a_copper_area_do_not_count():
    parts = _part("R1", ("+5V", 0, 0)), _part("R2", ("+5V", 10, 0))
    assert _score(*parts).length_mm == 10
    assert _score(*parts, poured=["+5V"]).length_mm == 0


@pytest.mark.parametrize(("sides", "kinds", "crossings"), [
    (("F.Cu", "F.Cu"), ("smd", "smd"), 1), (("F.Cu", "B.Cu"), ("smd", "smd"), 0), (("F.Cu", "B.Cu"), ("smd", "thru_hole"), 1),
])
def test_crossings(sides, kinds, crossings):
    found = _score(
        _part("R1", ("A", 0, 0), side=sides[0], kind=kinds[0]), _part("R2", ("A", 10, 10), side=sides[0], kind=kinds[0]),
        _part("R3", ("B", 0, 10), side=sides[1], kind=kinds[1]), _part("R4", ("B", 10, 0), side=sides[1], kind=kinds[1]),
    )
    assert found.crossings == crossings
    assert found.score == round(found.length_mm + 50 * crossings, 1)


def test_what_to_move():
    found = _score(
        _part("U1", ("+3V3", 50, 50), ("GND", 50, 52), ("OUT", 52, 50)), _part("R1", ("OUT", 90, 50), ("LED", 92, 50)),
        _part("D1", ("LED", 57, 50), ("GND", 59, 50)), _part("C1", ("+3V3", 50, 60), ("GND", 51, 60)),
        _part("C2", ("+3V3", 50, 48.5), ("GND", 51, 48.5)),
        edge=[Position(0, 0), Position(91, 80)],
    ).to_dict()
    assert found["parts_far_from_what_they_connect_to"][0]["reference"] == "R1"
    assert found["capacitors_far_from_their_pin"] == [{"reference": "C1", "pin": "U1.1", "net": "+3V3", "mm": 10}]
    assert found["not_on_the_board"] == ["R1"]


def test_compare():
    def of(length: float, crossings: int) -> Placement:
        return Placement(length_mm=length, crossings=crossings)

    assert compare_placements(of(100, 5), of(80.5, 3)) == (
        "The connections get 19.5 mm shorter (100 to 80.5), with 2 fewer crossings (5 to 3)."
    )
    assert compare_placements(of(100, 5), of(100, 6)) == (
        "The connections stay as long as they are, with 1 more crossings (5 to 6)."
    )
    assert compare_placements(of(100, 5), of(110, 5)) == "The connections get 10 mm longer (100 to 110), with 5 crossings as before."
    assert compare_placements(of(100, 5), of(100, 5)) == ""


@pytest.mark.kicad
def test_a_draft_says_what_moving_does(tmp_path):
    shutil.copytree(REFERENCE, tmp_path / "kicad11")
    board = tmp_path / "kicad11" / "kicad11.kicad_pcb"
    before = placement_of(board)
    draft = drafts.make(str(board), [{"action": "move_footprint", "reference": "R2", "x": 95, "y": 100}], about=["As asked."])
    assert draft.about[0] == "As asked." and draft.about[1].startswith("The connections get ") and "shorter" in draft.about[1]
    drafts.place(draft.id)
    assert placement_of(board.with_suffix(".kicad_sch")).length_mm < before.length_mm
