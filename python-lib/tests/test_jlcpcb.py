"""Tests for where JLCPCB puts the parts, and how far it turns them."""

from __future__ import annotations

import csv
import io
from typing import Dict

import pytest

from kiassist_utils.kicad.jlcpcb import checklist, place_parts, positions_csv, rule_for
from kiassist_utils.kicad_parser.models import Position
from kiassist_utils.kicad_parser.pcb import PCBBoard, PCBFootprint, PCBPad


def pad(number: str, x: float, y: float, width: float = 1.0, height: float = 1.0, **more) -> PCBPad:
    return PCBPad(number, "smd", more.pop("shape", "rect"), Position(x, y), width, height, **more)


def footprint(reference: str, *pads: PCBPad, at=(100.0, 50.0), back: bool = False, **properties: str) -> PCBFootprint:
    return PCBFootprint("Lib:Name", reference, "", "B.Cu" if back else "F.Cu", Position(*at), pads=list(pads),
                        properties=properties)


def row(reference: str, package: str, rotation: float = 0, side: str = "top", at=(100.0, -50.0)) -> Dict[str, str]:
    return {"Ref": reference, "Val": "x", "Package": package, "PosX": f"{at[0]:f}", "PosY": f"{at[1]:f}",
            "Rot": f"{rotation:f}", "Side": side}


THREE = (pad("1", 99, 49), pad("2", 99, 51), pad("3", 101, 50))


@pytest.mark.parametrize("package, lcsc, rotation", [
    ("SOT-23", "", 180), ("SOT-23-6", "", -90), ("SOT-23-5_HandSoldering", "", 180), ("SOT-23-6", "C7843", 180),
    ("SOT-23-6", "C1", -90), ("SOIC-8_3.9x4.9mm_P1.27mm", "", 270), ("TSOT-23-6", "", -90), ("TSOT-23-8", "", 180),
    ("SOP-18_7.0x12.5mm_P1.27mm", "", 0), ("SOP-8_5.28x5.23mm_P1.27mm", "", 270),
])
def test_the_rule_for_a_package(package, lcsc, rotation):
    assert rule_for(package, lcsc).rotation == rotation


def test_a_part_without_a_rule_stays_as_it_is():
    assert rule_for("R_0603_1608Metric") is None
    assert rule_for("SENSORM-SMD_XYZ", "C7843") is None  # a rule for one part is about KiCad's footprint of it


def test_a_footprint_from_jlcpcb_is_not_turned():
    for name in ("SOIC-8_L4.9-W3.9-P1.27-LS6.0-BL", "LQFP-48_L7.0-W7.0-P0.50-LS9.0-BL"):
        rule = rule_for(name, "C7843")
        assert rule.rotation == 0 and rule.is_sure


def test_every_rule_can_be_read():
    from kiassist_utils.kicad.jlcpcb import _rules

    assert len(_rules()) == 80 and sum(bool(rule.checked) for rule in _rules()) == 28


@pytest.mark.parametrize("side, kicad, expected", [
    ("top", 0, 180), ("top", 90, 270), ("top", 270, 90), ("bottom", 0, 0), ("bottom", 30, 330), ("bottom", 180, 180),
])
def test_both_sides(side, kicad, expected):
    board = PCBBoard(footprints=[footprint("Q1", *THREE, back=side == "bottom")])
    placed, = place_parts([row("Q1", "SOT-23", kicad, side)], board)
    assert (placed.rotation, placed.side) == (expected, side.title())


def test_a_connector_is_placed_by_its_middle():
    header = footprint("J1", *(pad(str(n + 1), 100, 50 + 2.54 * n, 1.7, 1.7) for n in range(4)))
    # Counted from a drill origin at 90, 60.
    placed, = place_parts([row("J1", "PinHeader_1x04_P2.54mm_Vertical", at=(10.0, 10.0))], PCBBoard(footprints=[header]))
    assert (placed.x, placed.y) == (10.0, pytest.approx(10 - 3.81))
    assert (placed.first_pad, placed.first_pad_at) == ("1", (10.0, 10.0))


@pytest.mark.parametrize("side, rotation, moved", [
    ("top", 0, (1.44, 0)), ("top", 90, (0, 1.44)), ("bottom", 180, (-1.44, 0)),
])
def test_a_part_that_jlcpcb_measures_from_another_point(side, rotation, moved):
    board = PCBBoard(footprints=[footprint("J1", pad("1", 99, 50), pad("2", 101, 50), pad("3", 100, 50))])
    placed, = place_parts([row("J1", "USB_C_Receptacle_XKB_U262-16XN-4BVC11", rotation, side)], board)
    assert (placed.x - 100, placed.y + 50) == (pytest.approx(moved[0], abs=1e-4), pytest.approx(moved[1], abs=1e-4))


def test_the_user_has_the_last_word():
    turned = footprint("Q1", *THREE, **{"jlcpcb rotation offset": " 90° "})
    placed, = place_parts([row("Q1", "SOT-23")], PCBBoard(footprints=[turned]))
    assert placed.rotation == 90 and "set by you" in checklist([placed], "board")
    nonsense = footprint("Q1", *THREE, **{"JLCPCB Rotation Offset": "a bit"})
    assert place_parts([row("Q1", "SOT-23")], PCBBoard(footprints=[nonsense]))[0].rotation == 180


def test_what_to_look_at():
    two = pad("1", 99, 50), pad("2", 101, 50)
    board = PCBBoard(footprints=[
        footprint("R1", *two), footprint("D1", *two), footprint("Q1", *THREE), footprint("C1", two[0], pad("2", 101, 50, 2)),
    ])
    rows = [row("R1", "R_0603"), row("Q1", "SOT-23"), row("D1", "D_SOD-123", side="bottom"), row("C1", "C|odd")]
    placed = place_parts(rows, board, {"Q1": "C8545"}, {"D1"})
    text = checklist(placed, "main")
    assert "| Q1 | x | SOT-23 | C8545 | 180° | +180° for this package | 2026-11-22 | 1 | 99 | -49 |" in text
    assert "## Bottom" in text and "| D1 |" in text and "| R1 |" not in text and "C\\|odd" in text
    assert "1 more part without a direction" in text
    assert "| no rule for this package | never |" in text


def test_the_file_that_jlcpcb_reads():
    placed = place_parts([row("R10", "R_0603"), row("R2", "R_0603", 90), row("X9", "gone", 90, "bottom")], PCBBoard(
        footprints=[footprint("R10", *THREE[:2]), footprint("R2", *THREE[:2])],
    ))
    rows = list(csv.reader(io.StringIO(positions_csv(placed))))
    assert rows[0] == ["Designator", "Mid X", "Mid Y", "Layer", "Rotation"]
    assert [(r[0], r[3], r[4]) for r in rows[1:]] == [("R2", "Top", "90"), ("R10", "Top", "0"), ("X9", "Bottom", "90")]


def test_a_pad_with_a_shape_of_its_own():
    text = """(kicad_pcb (version 20261031) (layers (0 "F.Cu" signal) (2 "B.Cu" signal))
      (footprint "L:X" (layer "F.Cu") (transform (translate 10 20) (rotate 90) (scale 1 1))
        (property "Reference" "U1") (property "Mine" "yes")
        (pad "1" smd rect (at 0 0 90) (size 2 1) (layers "F.Cu"))
        (pad "2" smd custom (at 4 0 90) (size 1 1) (layers "F.Cu")
          (primitives (gr_poly (pts (xy 0 0) (xy 3 0) (xy 3 1)) (width 0) (fill yes))))))"""
    from kiassist_utils.kicad_parser.sexpr import parse

    part, = PCBBoard._from_tree(parse(text)).footprints
    assert part.properties["Mine"] == "yes"
    assert (part.pads[1].position.x, part.pads[1].position.y) == (10, 16)  # turned a quarter counterclockwise
    middle = part.middle()  # from 1 below the first pad to 3 above the second
    assert (middle.x, middle.y) == (pytest.approx(10.25), pytest.approx((21 + 13) / 2))
