"""Tests for a board edge that fits into an enclosure."""

from __future__ import annotations

import math
import shutil
from pathlib import Path
from typing import List, Tuple

import pytest

from kiassist_utils.kicad.drafts import drafts
from kiassist_utils.kicad.enclosure import Cut, circle_points, cuts_of, outline_with_cuts, rounded
from kiassist_utils.kicad.fit_print import _sheet, fit_print
from kiassist_utils.kicad.schematic_edits import EditError
from kiassist_utils.kicad.session import KiCadError

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"


def _closed(pieces) -> bool:
    return all(math.dist(a[-1], b[1]) < 1e-6 for a, b in zip(pieces, [*pieces[1:], pieces[0]]))


def _area(pieces) -> float:
    """The area inside, with every arc as many short lines."""
    points: List[Tuple[float, float]] = []
    for piece in pieces:
        points.append(piece[1])
        if piece[0] == "arc":
            (ax, ay), (bx, by), (cx, cy) = piece[1:]
            d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
            x = ((ax**2 + ay**2) * (by - cy) + (bx**2 + by**2) * (cy - ay) + (cx**2 + cy**2) * (ay - by)) / d
            y = ((ax**2 + ay**2) * (cx - bx) + (bx**2 + by**2) * (ax - cx) + (cx**2 + cy**2) * (bx - ax)) / d
            start, end = math.atan2(ay - y, ax - x), math.atan2(cy - y, cx - x)
            turn = (end - start + math.pi) % (2 * math.pi) - math.pi
            radius = math.hypot(ax - x, ay - y)
            points += [(x + radius * math.cos(start + turn * n / 200), y + radius * math.sin(start + turn * n / 200)) for n in range(1, 200)]
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(points, [*points[1:], points[0]]))) / 2


def test_round_corners():
    sharp = rounded([(0, 0, 0), (10, 0, 0), (10, 5, 0), (0, 5, 0)])
    assert [piece[0] for piece in sharp] == ["line"] * 4 and _closed(sharp) and _area(sharp) == 50
    soft = rounded([(0, 0, 1), (10, 0, 1), (10, 5, 1), (0, 5, 1)])
    assert [piece[0] for piece in soft].count("arc") == 4 and _closed(soft)
    assert _area(soft) == pytest.approx(50 - 4 + math.pi, abs=0.01)
    # An L: the inner corner is rounded the other way, which adds to the board.
    ell = rounded([(0, 0, 0), (10, 0, 0), (10, 5, 0), (5, 5, 1), (5, 10, 0), (0, 10, 0)])
    assert _closed(ell) and _area(ell) == pytest.approx(75 + 1 - math.pi / 4, abs=0.01)
    with pytest.raises(EditError, match="too close together"):
        rounded([(0, 0, 3), (5, 0, 3), (5, 20, 0), (0, 20, 0)])
    with pytest.raises(EditError, match="at least three"):
        rounded([(0, 0, 0), (0, 0, 0), (1, 1, 0)])


def _distance_to(pieces, x: float, y: float) -> float:
    """How close the edge comes to a point, tried at the ends and middles of its pieces."""
    return min(math.dist((x, y), point) for piece in pieces for point in piece[1:])


def test_a_boss_at_a_corner_is_followed():
    cuts = cuts_of([{"x": 22, "y": sy * 38.5, "diameter": 7.5} for sy in (-1, 1)])
    outline = outline_with_cuts(58, 86, 2, cuts)
    assert _closed(outline.pieces) and not outline.holes and not outline.circles
    for sy in (-1, 1):
        assert _distance_to(outline.pieces, 22, sy * 38.5) == pytest.approx(3.75 + 1)
    # The two corners on the left are plain.
    assert any(piece[0] == "arc" and piece[1][0] < -26 for piece in outline.pieces)


@pytest.mark.parametrize("x, y, kind", [
    (0, -20, "edge"), (30, 0, "edge"), (0, 20, "edge"), (-30, 5, "edge"), (5, 5, "inside"), (28.5, 18.5, "corner"),
    (-28.5, 18.5, "corner"), (60, 0, "beside"),
])
def test_where_a_cutout_is(x, y, kind):
    plain = _area(outline_with_cuts(60, 40, 0, []).pieces)
    outline = outline_with_cuts(60, 40, 0, [Cut(x, y, 2, 2, 2)])
    assert _closed(outline.pieces) and len(outline.circles) == (kind == "inside")
    assert (_area(outline.pieces) < plain) == (kind in ("edge", "corner"))


def test_several_cutouts_at_one_edge():
    cuts = [Cut(x, -20, 2, 3, 1) for x in (10, -10, 0)] + [Cut(x, 20, 2, 3, 1) for x in (-10, 10)]
    outline = outline_with_cuts(60, 40, 2, cuts)
    assert _closed(outline.pieces) and _area(outline.pieces) < 2400 - 5 * 4 * 3 + 20
    with pytest.raises(EditError, match="reach into each other"):
        outline_with_cuts(60, 40, 2, [Cut(0, -20, 5, 3, 1), Cut(6, -20, 5, 3, 1)])
    with pytest.raises(EditError, match="same corner"):
        outline_with_cuts(60, 40, 2, [Cut(29, 19, 2, 2, 1), Cut(28, 18, 3, 3, 1)])


def test_what_an_edit_can_say():
    boss, slot = cuts_of([{"x": 1, "y": 2, "diameter": 6}, {"x": 0, "y": 0, "width": 10, "height": 4}])
    assert boss.is_round and boss.radius == 4 and (slot.half_width, slot.half_height, slot.radius) == (5, 2, 1)
    for wrong, message in (
        ([{"x": 1, "y": 2}], "width must be a number"), ([{"x": 1, "y": 2, "diameter": 6, "width": 1}], "either a diameter"),
        ([{"x": 1, "y": 2, "size": 6}], "takes no 'size'"), ({"x": 1}, "list of objects"),
        ([{"x": 0, "y": 0, "width": 2, "height": 2, "radius": 3}], "half its shorter side"),
    ):
        with pytest.raises(EditError, match=message):
            cuts_of(wrong)
    assert min(math.hypot(*p) for p in circle_points(0, 0, 5)) >= 5


# A wall-mounted box: four pillars for the lid at the corners, four posts for the board.
BOX = {
    "action": "fit_enclosure", "width": 58, "height": 86, "corner_radius": 2,
    "cutouts": [{"x": sx * 22, "y": sy * 38.5, "diameter": 7.5, "what": "lid screw"} for sx in (-1, 1) for sy in (-1, 1)]
    + [{"x": 0, "y": 20, "width": 8, "height": 3}],
    "screws": [{"x": sx * 14.5, "y": sy * 31, "screw": "M2.5"} for sx in (-1, 1) for sy in (-1, 1)],
    "keepouts": [{"x": 0, "y": -36, "width": 12, "height": 8, "side": "back", "what": "battery"}],
}


@pytest.mark.kicad
def test_a_board_for_a_box(tmp_path):
    shutil.copytree(REFERENCE, tmp_path / "kicad11")
    board = tmp_path / "kicad11" / "kicad11.kicad_pcb"
    draft = drafts.make(str(board), [BOX])
    said, = draft.sentences
    assert said.startswith("Draw a board outline of 58 x 86 mm") and "5 cutouts (lid screw), 1 of them inside" in said
    assert "4 M2.5 mounting holes" in said and "1 area to keep free" in said
    assert any("height of the parts" in note for note in draft.notes)
    # KiCad takes the edge as closed, and nothing is on a hole.
    problems = [str(issue) for issue in draft.new_issues if issue.severity == "error"]
    assert not any("outline" in problem.lower() or "edge" in problem.lower() for problem in problems), problems
    # A cutout under a part is an error of the draft.
    under = drafts.make(str(board), [{**BOX, "cutouts": [{"x": 10, "y": 10, "width": 8, "height": 3}]}])
    assert any("Q1" in str(issue) for issue in under.new_issues if issue.severity == "error")
    kinds = [item.kind for item in draft.changes.created]
    assert kinds.count("Zone") == 5 and kinds.count("FootprintInstance") == 4 and "BoardArc" in kinds

    drafts.place(draft.id)
    again = drafts.make(str(board), [{**BOX, "replace": True, "cutouts": [], "screws": [], "keepouts": []}])
    assert again.sentences[0].startswith("Replace the board outline by one of 58 x 86 mm")


@pytest.mark.kicad
def test_an_outline_with_corners_and_an_area_to_keep_free(tmp_path):
    shutil.copytree(REFERENCE, tmp_path / "kicad11")
    board = str(tmp_path / "kicad11" / "kicad11.kicad_pcb")
    ell = [[80, 70], [150, 70], [150, 100], [120, 100], [120, 130], [80, 130]]
    draft = drafts.make(board, [
        {"action": "add_outline", "points": ell, "corner_radius": 2},
        {"action": "add_keepout", "x": 82, "y": 72, "width": 5, "height": 6, "name": "antenna"},
        {"action": "add_keepout", "points": [[90, 72], [95, 72], [95, 78]], "layers": ["B.Cu"], "no": ["vias"]},
    ])
    assert draft.sentences == [
        "Draw a board outline with 6 corners in 70 x 60 mm at 80, 70",
        "Keep the area antenna, 5 x 6 mm at 82, 72, free of tracks, vias, copper, pads, footprints on all copper layers",
        "Keep the area, 5 x 6 mm at 90, 72, free of vias on B.Cu",
    ]
    for wrong, message in (
        ({"action": "add_outline", "points": [[0, 0], [9, 9], [9, 0], [0, 9]]}, "crosses itself"),
        ({"action": "add_outline", "points": ell, "width": 5}, "either points"), ({"action": "add_outline"}, "Give width"),
        ({"action": "add_keepout", "x": 1}, "Give the points"),
        ({"action": "add_keepout", "points": ell, "no": ["dogs"]}, "no 'dogs'"),
        ({"action": "add_keepout", "points": ell, "layers": ["F.Mask"]}, "no copper layer"),
    ):
        with pytest.raises(EditError, match=message):
            drafts.make(board, [wrong])


def test_the_size_of_the_drawing_sheet():
    assert _sheet('(kicad_pcb (paper "A4")') == ("A4", 297, 210)
    assert _sheet('(kicad_pcb (paper "A3" portrait)') == ("A3", 297, 420)
    assert _sheet('(kicad_pcb (paper "User" 100.5 80)') == ("User", 100.5, 80)


@pytest.mark.kicad
def test_a_print_in_real_size(tmp_path):
    import pypdfium2

    shutil.copytree(REFERENCE, tmp_path / "kicad11")
    board = tmp_path / "kicad11" / "kicad11.kicad_pcb"
    with pytest.raises(KiCadError, match="no outline yet"):
        fit_print(str(board))
    drafts.place(drafts.make(str(board), [{"action": "add_outline", "width": 120, "height": 80, "x": 50, "y": 50}]).id)
    content = board.read_bytes()
    made = fit_print(str(board))
    assert board.read_bytes() == content and made["board"].startswith("120.")
    assert [Path(name).name for name in made["files"]] == ["kicad11_real-size_front.pdf", "kicad11_real-size_back.pdf"]
    for name in made["files"]:
        with pypdfium2.PdfDocument(name) as document:
            wide = [(right - left) / 72 * 25.4 for left, _, right, _ in (one.get_bounds() for one in document[0].get_objects())]
        assert any(abs(width - 120) < 0.6 for width in wide) and any(abs(width - 50) < 0.6 for width in wide)

    drafts.place(drafts.make(str(board), [{"action": "add_outline", "width": 300, "height": 80, "replace": True}]).id)
    with pytest.raises(KiCadError, match="A4 drawing sheet"):
        fit_print(str(board))
