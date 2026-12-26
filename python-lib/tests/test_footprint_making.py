"""Tests for making and changing footprints."""

from __future__ import annotations

import pytest

from kiassist_utils.footprint_making import (
    _box, _drawing_box, _drawn_on, _points, _touch, _wider, change_footprint, create_footprint, described,
)
from kiassist_utils.kicad.session import KiCadError
from kiassist_utils.kicad_parser.footprint import Footprint
from kiassist_utils.kicad_parser.sexpr import parse

SO8 = [
    {"numbers": "1-4", "x": -2.7, "y": -1.905, "pitch_y": 1.27, "width": 1.5, "height": 0.6},
    {"numbers": "5-8", "x": 2.7, "y": 1.905, "pitch_y": -1.27, "width": 1.5, "height": 0.6},
]
#: As KiCad's libraries draw them: an outline, silkscreen above and below, and a courtyard of four lines.
DRAWN = """(footprint "SO2" (version 20241229) (generator "pcbnew") (layer "F.Cu")
  (fp_line (start -1.5 -1.6) (end 1.5 -1.6) (stroke (width 0.12) (type solid)) (layer "F.SilkS"))
  (fp_line (start -2.5 -1.75) (end 2.5 -1.75) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))
  (fp_line (start 2.5 -1.75) (end 2.5 1.75) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))
  (fp_line (start 2.5 1.75) (end -2.5 1.75) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))
  (fp_line (start -2.5 1.75) (end -2.5 -1.75) (stroke (width 0.05) (type solid)) (layer "F.CrtYd"))
  (fp_rect (start -1.5 -1.5) (end 1.5 1.5) (stroke (width 0.1) (type solid)) (fill none) (layer "F.Fab"))
  (pad "1" smd rect (at -1.75 0) (size 1 0.5) (layers "F.Cu" "F.Paste" "F.Mask"))
  (pad "2" smd rect (at 1.75 0 180) (size 1 0.5) (layers "F.Cu" "F.Paste" "F.Mask")))"""


def made(pads=SO8, body=(3.9, 4.9), **more) -> tuple[Footprint, dict]:
    return create_footprint("TEST", pads, body, **more)


def at(footprint: Footprint) -> dict:
    return {pad.number: (pad.position.x, pad.position.y) for pad in footprint.pads}


def silk_is_clear(footprint: Footprint) -> bool:
    boxes = []
    for graphic in _drawn_on(footprint, "F.SilkS"):
        xs, ys = zip(*((float(node[1]), float(node[2])) for node in _points(graphic.raw_tree)))
        boxes.append(_wider((min(xs), min(ys), max(xs), max(ys)), 0.1))
    return bool(boxes) and not any(_touch(box, _box(pad)) for box in boxes for pad in footprint.pads)


class TestNewOnes:
    def test_rows(self):
        footprint, answer = made()
        assert at(footprint) == {
            "1": (-2.7, -1.905), "2": (-2.7, -0.635), "3": (-2.7, 0.635), "4": (-2.7, 1.905),
            "5": (2.7, 1.905), "6": (2.7, 0.635), "7": (2.7, -0.635), "8": (2.7, -1.905),
        }
        assert answer["pads_reach"] == {"left": -3.45, "top": -2.205, "right": 3.45, "bottom": 2.205}
        assert answer["body"] == {"left": -1.95, "top": -2.45, "right": 1.95, "bottom": 2.45}
        assert answer["courtyard"] == {"left": -3.7, "top": -2.7, "right": 3.7, "bottom": 2.7}
        assert answer["smallest_gap"] == 0.67 and "problems" not in answer and "note" not in answer
        assert footprint.attributes == ["smd"] and silk_is_clear(footprint)
        assert {one.key for one in footprint.properties} == {"Reference", "Value"}

    def test_the_mark_is_at_pin_1(self):
        for pads in (SO8, [{**SO8[0], "numbers": "4-1"}, {**SO8[1], "numbers": "8-5"}]):
            footprint, _ = made(pads)
            first = at(footprint)["1"]
            [mark] = [one for one in _drawn_on(footprint, "F.SilkS") if one.tag == "fp_poly"]
            tip = min((float(x) - first[0]) ** 2 + (float(y) - first[1]) ** 2 for _, x, y in _points(mark.raw_tree))
            assert tip < 1.5 ** 2
            [outline] = [one for one in _drawn_on(footprint, "F.Fab") if one.tag == "fp_poly"]
            assert len(_points(outline.raw_tree)) == 5  # a corner is cut off

    def test_holes(self):
        pads = [
            {"numbers": "1-3", "x": 0, "y": 0, "pitch_x": 2.54, "width": 1.7, "drill": 1},
            {"x": 2.54, "y": 5, "width": 3.2, "drill": 3.2, "type": "np_thru_hole"},
        ]
        footprint, answer = made(pads, None, courtyard=0.5)
        assert [pad.shape for pad in footprint.pads] == ["rect", "circle", "circle", "circle"]
        assert [pad.type for pad in footprint.pads] == ["thru_hole"] * 3 + ["np_thru_hole"]
        assert footprint.attributes == ["through_hole"] and "No body" in answer["note"] and answer["courtyard"]["left"] == -1.35

    def test_names_of_a_ball_grid(self):
        pads = [
            {"numbers": f"{row}1-{row}4", "x": -0.75, "y": y, "pitch_x": 0.5, "width": 0.3, "shape": "circle"}
            for row, y in (("A", -0.25), ("B", 0.25))
        ]
        assert list(at(made(pads, (2.2, 1.2))[0])) == ["A1", "A2", "A3", "A4", "B1", "B2", "B3", "B4"]

    def test_what_is_wrong_is_told(self):
        problems = made([{"numbers": "1-2", "x": 0, "y": 0, "pitch_x": 0.5, "width": 0.45}])[1]["problems"]
        assert problems == ["Pads 1 and 2 are less than 0.1 mm apart."]
        assert "on top" in made([{"numbers": "1-2", "x": 0, "y": 0, "pitch_x": 0.5, "width": 0.6}])[1]["problems"][0]
        assert "copper" in made([{"numbers": "1", "x": 0, "y": 0, "width": 1.1, "drill": 1}])[1]["problems"][0]

    @pytest.mark.parametrize("pads, body, problem", [
        ([], None, "Give pads"), ("1-4", None, "list"), ([{"numbers": "1"}], None, "x, y, width"),
        ([{"numbers": "1-2", "x": 0, "y": 0, "width": 1}], None, "pitch"), ([{"number": "1", "x": 0, "y": 0, "width": 1}], None, "know number"),
        ([{"numbers": "1", "x": 0, "y": 0, "width": -1}], None, "above 0"), ([{"numbers": "1", "x": "left", "y": 0, "width": 1}], None, "left"),
        ([{"numbers": "1", "x": 0, "y": 0, "width": 1, "shape": "star"}], None, "star"),
        ([{"numbers": "1", "x": 0, "y": 0, "width": 1, "type": "thru_hole"}], None, "needs a drill"),
        ([{"numbers": "1", "x": 0, "y": 0, "width": 1, "type": "smd", "drill": 1}], None, "has a drill"),
        ([{"numbers": "1-99999", "x": 0, "y": 0, "width": 1, "pitch_x": 1}], None, "too many"), (SO8, [3], "body"), (SO8, [2, 2, 1, 1], "body"),
    ])
    def test_what_cannot_be_made(self, pads, body, problem):
        with pytest.raises(KiCadError, match=problem):
            made(pads, body)

    def test_a_name_that_is_a_path(self):
        with pytest.raises(KiCadError, match="name"):
            create_footprint("a/b", SO8)


class TestChanges:
    def test_longer_pads(self):
        footprint, _ = made()
        answer = change_footprint(footprint, [{"numbers": "1-8", "outside": 0.4}])
        assert answer["pads_reach"] == {"left": -3.85, "top": -2.205, "right": 3.85, "bottom": 2.205}
        assert answer["courtyard"] == {"left": -4.1, "top": -2.7, "right": 4.1, "bottom": 2.7}
        assert {pad.size for pad in footprint.pads} == {(1.9, 0.6)} and at(footprint)["1"] == (-2.9, -1.905)
        change_footprint(footprint, [{"numbers": "all", "inside": -0.4}])
        assert {pad.size for pad in footprint.pads} == {(1.5, 0.6)} and at(footprint)["1"] == (-3.1, -1.905)

    def test_a_pad_that_is_turned(self):
        for angle, size in ((0, (0.6, 1.5)), (90, (1.5, 0.6)), (270, (1.5, 0.6))):
            pads = "".join(
                f'(pad "{number}" smd rect (at {place} {angle}) (size {size[0]} {size[1]}) (layers "F.Cu"))'
                for number, place in (("1", "0.5 -3"), ("2", "-0.5 3"))
            )
            footprint = Footprint._from_tree(parse(f'(footprint "X" (layer "F.Cu") {pads})'))
            change_footprint(footprint, [{"numbers": "1-2", "outside": 0.4}])
            assert [_box(pad) for pad in footprint.pads] == [pytest.approx((0.2, -4.15, 0.8, -2.25)), pytest.approx((-0.8, 2.25, -0.2, 4.15))]

    def test_wide_pads_of_a_chip_resistor(self):
        footprint, _ = made([{"numbers": "1-2", "x": -0.8, "y": 0, "pitch_x": 1.6, "width": 0.8, "height": 0.95}], (1.6, 0.8))
        assert change_footprint(footprint, [{"numbers": "all", "outside": 0.3}])["pads_reach"]["right"] == 1.5

    def test_drawings_that_kicad_made_are_kept(self):
        footprint = Footprint._from_tree(parse(DRAWN))
        answer = change_footprint(footprint, [{"numbers": "1-2", "outside": 0.5}])
        assert answer["courtyard"] == {"left": -3.0, "top": -1.75, "right": 3.0, "bottom": 1.75}
        assert len(_drawn_on(footprint, "F.CrtYd")) == 4 and _drawing_box(footprint, "F.SilkS") == (-1.5, -1.6, 1.5, -1.6)
        assert len(footprint.pads[0].raw_tree) and "problems" not in answer

    def test_silkscreen_is_taken_off_the_pads(self):
        footprint = Footprint._from_tree(parse(DRAWN))
        answer = change_footprint(footprint, add_pads=[{"numbers": "3", "x": 0, "y": -1.6, "width": 0.5}])
        assert silk_is_clear(footprint) and len(_drawn_on(footprint, "F.SilkS")) == 2
        assert answer["courtyard"]["top"] == -2.1 and "1 lines" in answer["changed"][-1]

    def test_a_missing_courtyard_is_added(self):
        footprint = Footprint._from_tree(parse('(footprint "X" (layer "F.Cu") (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))'))
        assert "no courtyard" in described(footprint)["problems"][0]
        answer = change_footprint(footprint, [{"numbers": "1", "width": 2}])
        assert answer["courtyard"]["right"] == 1.25 and "courtyard added" in answer["changed"]

    def test_numbers_and_pads(self):
        footprint, _ = made()
        change_footprint(footprint, [{"numbers": "1", "new_numbers": "8"}, {"numbers": "8", "new_numbers": "1"}], remove_pads=["2-3"])
        assert set(at(footprint)) == {"1", "4", "5", "6", "7", "8"} and at(footprint)["1"] == (2.7, -1.905)
        change_footprint(footprint, [{"numbers": "4, 5", "move_y": 0.1, "height": 0.4}])
        assert at(footprint)["4"] == (-2.7, 2.005) and {pad.size[1] for pad in footprint.pads if pad.number in "45"} == {0.4}

    def test_a_new_body(self):
        footprint, _ = made(courtyard=0.5)
        answer = change_footprint(footprint, body=[3.9, 6])
        assert answer["body"]["bottom"] == 3 and answer["courtyard"]["bottom"] == 3.5 and len(_drawn_on(footprint, "F.CrtYd")) == 1

    def test_only_the_words(self):
        footprint, before = made()
        answer = change_footprint(footprint, description="SO-8", tags="so")
        assert (footprint.description, footprint.tags) == ("SO-8", "so")
        assert answer == {"changed": ["description", "tags"], **before}

    @pytest.mark.parametrize("change, problem", [
        ({}, "Nothing"), ({"pads": [{"numbers": "9", "width": 1}]}, "no pad '9'"), ({"pads": [{"numbers": "1"}]}, "what to change"),
        ({"pads": [{"numbers": "1", "longer": 1}]}, "know longer"), ({"pads": [{"numbers": "1-2", "x": 0, "y": 0}]}, "one place"),
        ({"pads": [{"numbers": "1", "outside": -2}]}, "Nothing would be left"), ({"pads": [{"numbers": "1-2", "new_numbers": "3"}]}, "1 numbers for 2"),
        ({"pads": [{"numbers": "1", "drill": 1}]}, "no through-hole"), ({"remove_pads": ["9"]}, "no pad '9'"),
    ])
    def test_what_cannot_be_done(self, change, problem):
        with pytest.raises(KiCadError, match=problem):
            change_footprint(made()[0], **change)

    def test_the_pad_in_the_middle_has_no_outside(self):
        footprint, _ = made([*SO8, {"numbers": "9", "x": 0, "y": 0, "width": 2.4, "height": 3.3}])
        with pytest.raises(KiCadError, match="in the middle"):
            change_footprint(footprint, [{"numbers": "all", "outside": 0.4}])
