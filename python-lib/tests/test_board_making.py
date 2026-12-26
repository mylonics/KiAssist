"""Outline, mounting holes and copper areas, made by the real KiCad 11 without a window."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Dict, List

import pytest

from kiassist_utils.kicad.board_edits import BoardEditor
from kiassist_utils.kicad.board_making import _middle, add_mounting_holes, add_outline, add_zone, parts_outside
from kiassist_utils.kicad.changeset import apply_changes, compare, take_snapshot
from kiassist_utils.kicad.cli import MIN_API_VERSION, find_kicad_cli, run_kicad_cli
from kiassist_utils.kicad.schematic_edits import EditError
from kiassist_utils.kicad.session import windowless

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"


@pytest.fixture
def board_file(tmp_path: Path) -> Path:
    shutil.copytree(REFERENCE, tmp_path / "kicad11")
    return tmp_path / "kicad11" / "kicad11.kicad_pcb"


def _named(board: Any) -> Dict[str, Any]:
    return {footprint.reference_field.text.value: footprint for footprint in board.get_footprints()}


def _drc(board_file: Path) -> List[str]:
    report = board_file.with_name("drc.json")
    run_kicad_cli(find_kicad_cli(MIN_API_VERSION).path, [
        "pcb", "drc", "--format", "json", "--severity-error", "--output", str(report), str(board_file),
    ])
    return [found["type"] for found in json.loads(report.read_text(encoding="utf-8"))["violations"]]


def test_parts_beside_the_board_do_not_pull_the_outline_away():
    assert _middle([(0, 10), (20, 30)], room=40) == 15
    assert _middle([(0, 10), (100, 110), (110, 120), (120, 130), (125, 135)], room=60) == 115


@pytest.mark.kicad
def test_outline(board_file):
    with windowless(board_file) as kicad:
        board = kicad.get_board()
        assert add_outline(board, 60, 50, corner_radius=3) == (
            "Draw a board outline of 60 x 50 mm with 3 mm round corners at 80, 75"
        )
        assert parts_outside(board) == "Not completely inside the outline: U1."
        [shape] = board.get_shapes()
        assert shape.proto.shape.rectangle.corner_radius.value_nm == 3_000_000

        with pytest.raises(EditError, match="already has an outline, 60 x 50 mm at 80, 75"):
            add_outline(board, 10, 10)
        said = add_outline(board, 40, 30, 90, 90, replace=True)
        assert said == "Replace the board outline by one of 40 x 30 mm at 90, 90"
        assert len(board.get_shapes()) == 1

        for wrong, message in (
            ({"width": 0, "height": 5}, "more than 0"), ({"width": "wide", "height": 5}, "a number of millimetres"),
            ({"width": 9, "height": 5, "corner_radius": 3}, "from 0 to 2.5"),
            ({"width": 9, "height": 5, "x": 1}, "both x and y"),
        ):
            with pytest.raises(EditError, match=message):
                add_outline(board, **wrong)


@pytest.mark.kicad
def test_mounting_holes(board_file):
    with windowless(board_file, libraries="footprint") as kicad:
        board = kicad.get_board()
        with pytest.raises(EditError, match="no outline yet"):
            add_mounting_holes(board)
        add_outline(board, 60, 50, 80, 75)
        assert add_mounting_holes(board, "M2") == (
            "Add 4 M2 mounting holes (H1, H2, H3, H4) at 83, 78; 137, 78; 83, 122; 137, 122"
        )
        assert add_mounting_holes(board, "M3", [[110, 80]]) == "Add 1 M3 mounting hole (H5) at 110, 80"
        hole = _named(board)["H5"]
        assert (hole.position.x, hole.position.y) == (110_000_000, 80_000_000)
        assert hole.attributes.not_in_schematic and not hole.reference_field.visible
        with pytest.raises(EditError, match="Use one of M2, M2.5, M3"):
            add_mounting_holes(board, "M9")
        with pytest.raises(EditError, match="do not fit"):
            add_mounting_holes(board, inset=30)
        with pytest.raises(EditError, match=r"list of \[x, y\]"):
            add_mounting_holes(board, positions=[5])


@pytest.mark.kicad
def test_zones(board_file):
    with windowless(board_file) as kicad:
        board = kicad.get_board()
        editor = BoardEditor(board)
        ground, supply, layer = editor._net("GND"), editor._net("+5V"), editor._layer("F.Cu")
        with pytest.raises(EditError, match="no outline yet"):
            add_zone(board, ground, [layer])
        add_outline(board, 60, 50, 80, 75)
        assert add_zone(board, ground, [layer, editor._layer("B.Cu")]) == (
            "Add a copper zone for GND on F.Cu, B.Cu over the whole board"
        )
        square = [[100, 80], [110, 80], [110, 90], [100, 90]]
        assert add_zone(board, supply, [layer], square, clearance=0.3, solid=True) == (
            "Add a copper zone for +5V on F.Cu with 4 corners in 10 x 10 mm at 100, 80, with priority 1"
        )
        with pytest.raises(EditError, match="The zone GND .* is in the same place"):
            add_zone(board, supply, [layer])
        with pytest.raises(EditError, match="GND has a copper area there already, on F.Cu"):
            add_zone(board, ground, [layer])
        for wrong, message in (
            ({"points": [[1, 1], [2, 2]]}, "three different points"), ({"clearance": -1}, "0 or more"),
            ({"priority": -1}, "whole number"), ({"layers": []}, "one copper layer"),
        ):
            with pytest.raises(EditError, match=message):
                add_zone(board, supply, **{"layers": [layer], **wrong})

        zones = {zone.net.name: zone for zone in board.get_zones()}
        assert zones["+5V"].clearance == 300_000 and zones["GND"].min_thickness == 250_000
        # 0 would leave the pads without a gap and without spokes.
        assert zones["GND"].connection.thermal_spokes.gap == zones["GND"].connection.thermal_spokes.width == 500_000


@pytest.mark.kicad
def test_an_area_around_others(board_file):
    """They keep their copper, and the ones above each other stay so."""
    with windowless(board_file) as kicad:
        board = kicad.get_board()
        editor = BoardEditor(board)
        ground, supply, front, back = editor._net("GND"), editor._net("+5V"), editor._layer("F.Cu"), editor._layer("B.Cu")
        add_outline(board, 60, 50, 80, 75)
        for left, top, size, net in ((90, 80, 20, supply), (95, 85, 5, ground), (120, 80, 5, supply)):
            corners = [[left, top], [left + size, top], [left + size, top + size], [left, top + size]]
            add_zone(board, net, [front], corners)
        assert add_zone(board, ground, [front, back]) == (
            "Add a copper zone for GND on F.Cu, B.Cu over the whole board, below the zones +5V, GND, which get a higher priority"
        )
        assert sorted((zone.net.name, zone.priority) for zone in board.get_zones()) == [("+5V", 1), ("+5V", 1), ("GND", 0), ("GND", 2)]
        add_zone(board, supply, [front], [[100, 105], [105, 105], [105, 110], [100, 110]])
        assert [zone.priority for zone in board.get_zones() if zone.net.name == "+5V"].count(1) == 3


@pytest.mark.kicad
def test_only_the_layers_without_one(board_file):
    with windowless(board_file) as kicad:
        board = kicad.get_board()
        editor = BoardEditor(board)
        add_outline(board, 60, 50, 80, 75)
        add_zone(board, editor._net("GND"), [editor._layer("B.Cu")])
        assert add_zone(board, editor._net("GND"), [editor._layer("F.Cu"), editor._layer("B.Cu")]) == (
            "Add a copper zone for GND on F.Cu over the whole board; on B.Cu it has one already"
        )


@pytest.mark.kicad
def test_placed_as_one_change_in_another_session(board_file, tmp_path):
    copy = tmp_path / "copy" / board_file.name
    shutil.copytree(board_file.parent, copy.parent)
    assert "invalid_outline" in _drc(board_file)
    with windowless(copy, libraries="footprint") as kicad:
        board = kicad.get_board()
        before = take_snapshot(board)
        add_outline(board, 60, 50, corner_radius=3)
        add_mounting_holes(board)
        add_zone(board, BoardEditor(board)._net("GND"), [BoardEditor(board)._layer("F.Cu")])
        board.refill_zones(max_poll_seconds=60, poll_interval_seconds=0.05)
        changes = compare(before, take_snapshot(board))
    with windowless(board_file) as kicad:
        board = kicad.get_board()
        apply_changes(board, changes, "test")
        assert [zone.filled for zone in board.get_zones()] == [True]
        assert {"H1", "H2", "H3", "H4"} <= _named(board).keys()
        board.save()
    assert not {"invalid_outline", "hole_clearance", "copper_edge_clearance"} & set(_drc(board_file))
