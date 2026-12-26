"""What is near a place on a board, where a part fits, and what the board is made of."""

from __future__ import annotations

import math
import shutil
from pathlib import Path

import pytest

from kiassist_utils.kicad.board_space import free_space, nearby, tracks_of, vias_of
from kiassist_utils.kicad.drafts import drafts
from kiassist_utils.kicad.session import KiCadError
from kiassist_utils.kicad.stackup import stackup_of
from kiassist_utils.kicad_parser.pcb import PCBBoard
from kiassist_utils.kicad_parser.sexpr import parse

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"


def _board(*items: str, setup: str = "") -> PCBBoard:
    return PCBBoard._from_tree(parse(
        '(kicad_pcb (version 20241229) (general (thickness 1.6)) (layers (0 "F.Cu" signal) (2 "B.Cu" signal)) '
        f"(setup {setup}) {' '.join(items)})"
    ))


def _outline(width: float, height: float) -> str:
    corners = ((0, 0), (width, 0), (width, height), (0, height), (0, 0))
    return " ".join(
        f'(gr_line (start {a} {b}) (end {c} {d}) (layer "Edge.Cuts"))' for (a, b), (c, d) in zip(corners, corners[1:])
    )


def _part(
    name: str, x: float, y: float, nets: tuple = ("A", "B"), side: str = "F", angle: float = 0, size: tuple = (2, 1),
    pitch: float = 1.0, kind: str = "smd", value: str = "",
) -> str:
    """A part with its pads in a row and a courtyard around it."""
    w, h = size[0] / 2, size[1] / 2
    pads = " ".join(
        f'(pad "{n}" {kind} rect (at {(n - 1 - (len(nets) - 1) / 2) * pitch} 0 {angle}) (size 0.5 0.5) (layers "{side}.Cu") (net "{net}"))'
        for n, net in enumerate(nets, 1)
    )
    return (
        f'(footprint "lib:{name}" (layer "{side}.Cu") (at {x} {y} {angle}) (property "Reference" "{name}") '
        f'(property "Value" "{value}") (fp_rect (start {-w} {-h}) (end {w} {h}) (layer "{side}.CrtYd")) {pads})'
    )


# ----------------------------------------------------------------- nearby


def test_distances_are_between_edges_and_between_pads():
    board = _board(
        _outline(40, 20), _part("U1", 10, 10, ("+3V3", "OUT", "GND"), size=(6, 6)),
        _part("C1", 15, 10, ("+3V3", "GND"), value="100nF"), _part("C2", 10, 16, ("OUT", "GND")),
        _part("C3", 10, 10, ("X", "Y"), side="B"), _part("R1", 30, 10),
    )
    found = nearby(board, "U1", 5)
    assert [(part["reference"], part["gap_mm"], part["centre_mm"], part["direction"], part["side"]) for part in found["parts"]] == [
        ("C3", 0, 0, "same place", "back"), ("C1", 1, 5, "right", "front"), ("C2", 2.5, 6, "below", "front"),
    ]
    c1 = found["parts"][1]
    assert c1["value"] == "100nF" and c1["position"] == {"x": 15, "y": 10}
    # Ground is on everything, so it is only named when nothing else is shared.
    assert c1["connected"] == [{"net": "+3V3", "from": "U1.1", "to": "C1.1", "mm": 5.5}]
    assert "connected" not in found["parts"][0]
    assert (found["place"], found["side"], found["to_board_edge_mm"]) == ("U1", "front", 7)


def test_a_pad_knows_its_net_and_who_else_is_on_it():
    board = _board(_part("U1", 10, 10, ("+3V3", "GND"), size=(4, 4)), _part("C1", 9, 14, ("+3V3", "GND")), _part("C2", 90, 10, ("GND", "+3V3")))
    found = nearby(board, "U1.1", 3.5)
    assert nearby(board, "U1:1", 3.5) == found
    assert found["net"] == "+3V3" and [part["reference"] for part in found["parts"]] == ["C1"]
    assert [(pad["pad"], pad["mm"]) for pad in found["same_net"]] == [("C1.1", 4.12), ("C2.2", 81)]


@pytest.mark.parametrize("place", ["15,10", "(15, 10)", "15 10", "15mm, 10mm"])
def test_a_point(place):
    found = nearby(_board(_part("C1", 15, 10), _part("C2", 19, 10)), place, 2)
    assert [(part["reference"], part["gap_mm"]) for part in found["parts"]] == [("C1", 0)]
    assert "net" not in found and "side" not in found


@pytest.mark.parametrize(("place", "message"), [
    ("U9", "no part 'U9' on the board. It has U1"), ("U1.7", "no pad '7'. Its pads are 1, 2"), ("", "Name a part"),
])
def test_places_that_are_not_there(place, message):
    with pytest.raises(KiCadError, match=message):
        nearby(_board(_part("U1", 10, 10)), place)


def test_turned_parts_are_measured_as_they_lie():
    board = _board(_part("U1", 0, 0, size=(2, 2)), _part("C1", 5, 0, angle=45, size=(4, 1)))
    # Of a bar that is turned by 45 degrees the lower left end is closest.
    assert nearby(board, "U1", 5)["parts"][0]["gap_mm"] == pytest.approx(5 - 1 - (4 + 1) / 2 / math.sqrt(2), abs=0.01)


# ----------------------------------------------------------------- tracks


def test_lengths_of_tracks_by_net_and_layer():
    def track(net: str, end: str, layer: str = "F.Cu", width: float = 0.2) -> str:
        return f'(segment (start 0 0) (end {end}) (width {width}) (layer "{layer}") (net "{net}"))'

    board = _board(
        _part("U1", 0, 0, ("/USB_P", "/USB_N", "OUT")),
        track("/USB_P", "3 4"), track("/USB_P", "10 0", "B.Cu", 0.3), track("/USB_N", "12 0"), track("OUT", "50 0"),
        '(arc (start 0 0) (mid 1 1) (end 2 0) (width 0.2) (layer "F.Cu") (net "/USB_N"))',
        '(via (at 1 1) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "/USB_P"))',
    )
    assert [row["net"] for row in tracks_of(board)["nets"]] == ["OUT", "/USB_N", "/USB_P"]
    pair = tracks_of(board, "/USB_*")
    assert [(row["net"], row["length_mm"], row["vias"]) for row in pair["nets"]] == [
        ("/USB_N", pytest.approx(12 + math.pi, abs=0.05), 0), ("/USB_P", 15, 1),
    ]
    assert pair["nets"][1]["layers"]["B.Cu"] == {"tracks": 1, "length_mm": 10, "widths": [0.3]} and "tracks" not in pair
    assert len(tracks_of(board, "/USB_P")["tracks"]) == 2
    with pytest.raises(KiCadError, match="no net '/USB_X'.*Close: /USB"):
        tracks_of(board, "/USB_X")


def test_vias_are_counted_and_those_of_a_net_are_listed():
    def via(x: float, net: str, size: float = 0.6) -> str:
        return f'(via (at {x} 1) (size {size}) (drill 0.3) (layers "F.Cu" "B.Cu") (net "{net}") (uuid "v{x}"))'

    few = vias_of(_board(_part("U1", 0, 0, ("GND", "/USB_P")), via(1, "GND"), via(2, "GND", 0.8), via(3, "/USB_P")))
    assert (few["count"], few["nets"], len(few["vias"])) == (3, {"GND": 2, "/USB_P": 1}, 3)
    assert few["sizes"][0] == {"size": 0.6, "drill": 0.3, "layers": "F.Cu - B.Cu", "count": 2}

    many = _board(_part("U1", 0, 0, ("GND", "/USB_P")), *(via(x, "GND") for x in range(500)), via(501, "/USB_P"))
    assert vias_of(many)["count"] == 501 and "vias" not in vias_of(many)
    assert vias_of(many, "/USB_*")["vias"] == [{"x": 501, "y": 1, "net": "/USB_P", "size": 0.6, "drill": 0.3, "id": "v501"}]
    assert vias_of(many, "GND")["not_shown"].endswith("more vias.")
    with pytest.raises(KiCadError, match="no net 'GDN'.*Close: GND"):
        vias_of(many, "GDN")


def test_the_gap_of_a_pair():
    def track(net: str, start: str, end: str, layer: str = "F.Cu", width: float = 0.2) -> str:
        return f'(segment (start {start}) (end {end}) (width {width}) (layer "{layer}") (net "{net}"))'

    parts = _part("U1", 0, 0, ("/D+", "/D-", "/CLK", "STOP"))
    board = _board(
        parts,
        # Side by side for 30 mm, once in two pieces and drawn from the other end, then 10 mm apart by more.
        track("/D+", "10 10", "40 10"), track("/D-", "40 10.4", "25 10.4"), track("/D-", "25 10.4", "10 10.4"),
        track("/D+", "40 10", "50 10"), track("/D-", "40 10.7", "50 10.7"),
        track("/D+", "60 10", "70 20", "B.Cu", 0.3), track("/D-", "60 10.7071", "70 20.7071", "B.Cu", 0.3),
        track("/D+", "0 0", "5 9"), track("/D-", "0 3", "9 3"), track("/CLK", "10 11", "40 11"),
    )
    pairs = tracks_of(board)["pairs"]
    assert pairs == tracks_of(board, "/D*")["pairs"] == [
        {"nets": ["/D+", "/D-"], "layer": "F.Cu", "gap_mm": 0.2, "side_by_side_mm": 30, "elsewhere_gap_mm": [0.5]},
        {"nets": ["/D+", "/D-"], "layer": "B.Cu", "gap_mm": pytest.approx(0.2, abs=0.001), "side_by_side_mm": pytest.approx(13.64, abs=0.01)},
    ]
    assert "pairs" not in tracks_of(_board(parts, track("/D+", "10 10", "40 10"), track("/CLK", "10 11", "40 11")))


# ------------------------------------------------------------- free space


def test_a_part_goes_to_its_pin_with_the_right_pad_first():
    board = _board(
        _outline(40, 30), _part("U1", 20, 15, ("+3V3", "OUT", "GND"), size=(6, 6), pitch=2), _part("C1", 2, 2, ("GND", "+3V3")),
    )
    found = free_space(board, "U1.1", "C1")
    best = found["places"][0]
    # Pin 1 is 1 mm inside of the left side, so the capacitor lies left of it, turned so that +3V3 is at the chip.
    assert (best["x"], best["y"], best["rotation"], best["mm"]) == (16, 15, 0, 1.5)
    assert found["side"] == "front" and found["size"] == {"width": 2, "height": 1}
    # The places are really different ones.
    assert all(math.dist((a["x"], a["y"]), (b["x"], b["y"])) >= 1 for a in found["places"] for b in found["places"] if a is not b)
    # With a rotation of its own the wrong pad is closest.
    assert free_space(board, "U1.1", "C1", rotation=180)["places"][0]["mm"] == 2.5


def test_the_side_is_the_one_of_the_pin():
    parts = _part("U1", 20, 15, ("+3V3", "GND"), side="B", size=(6, 6)), _part("C1", 2, 2, ("+3V3", "GND"))
    board = _board(_outline(40, 30), *parts)
    assert free_space(board, "U1.1", "C1")["side"] == "back"
    # On the front there is nothing in the way.
    front = free_space(board, "U1.1", "C1", side="front")
    assert (front["side"], front["places"][0]["mm"]) == ("front", 0)


def test_through_holes_block_both_sides():
    pins = _part("J1", 20, 15, ("A", "B"), kind="thru_hole", size=(2, 1), pitch=1)
    box = dict(width=1, height=1, side="back")
    on_top = free_space(_board(_outline(40, 30), pins), "20,15", **box)["places"][0]
    # Half of the box, half of the pad, and a quarter of a millimetre between them.
    assert on_top["mm"] == 1.0 and on_top["x"] == 20
    assert free_space(_board(_outline(40, 30), pins.replace("thru_hole", "smd")), "20,15", **box)["places"][0]["mm"] == 0


def test_the_edge_and_keepouts():
    keepout = (
        '(zone (net 0) (layers "F.Cu" "B.Cu") (keepout (tracks allowed) (vias allowed) (pads allowed) (copperpour allowed) '
        "(footprints not_allowed)) (polygon (pts (xy 5 0) (xy 40 0) (xy 40 30) (xy 5 30))))"
    )
    box = dict(width=2, height=2)
    assert free_space(_board(_outline(40, 30)), "0,15", **box)["places"][0]["x"] == 1.5
    assert free_space(_board(_outline(40, 30), keepout), "20,15", **box)["places"][0]["x"] == 4
    copper = keepout.replace("(copperpour allowed)", "(copperpour not_allowed)").replace("(footprints not_allowed)", "(footprints allowed)")
    assert free_space(_board(_outline(40, 30), copper), "20,15", **box)["places"][0]["x"] == 20
    with pytest.raises(KiCadError, match="There is no room for a box of 50 x 2 mm on the front"):
        free_space(_board(_outline(40, 30)), "20,15", width=50, height=2)


def test_what_does_fit_when_there_is_no_room():
    """So that nobody has to ask again with one size after the other."""
    full = _part("U1", 20, 15, ("A",), size=(38, 28))
    with pytest.raises(KiCadError, match=r"on the front of the board\. On the back there is room, 0 mm from 20, 15\."):
        free_space(_board(_outline(40, 30), full), "20,15", width=10, height=10)
    with pytest.raises(KiCadError, match=r"Nor on the other side\. About 32 x 24 mm is the largest that fits, 0 mm from 20, 15\."):
        free_space(_board(_outline(40, 30)), "20,15", width=40, height=30)
    with pytest.raises(KiCadError, match=r"on the front of the board\. Nor on the other side\.$"):
        free_space(_board(_outline(40, 30)), "20,15", width=900, height=900)


def test_a_footprint_that_only_the_board_has():
    """Its library is not on this computer, but another part shows how large it is."""
    found = free_space(_board(_outline(40, 30), _part("C1", 10, 10)), "30,20", "lib:C1")
    assert found["places"][0]["mm"] == 0 and found["size"] == {"width": 2, "height": 1}


def test_a_box_lies_down_when_it_does_not_fit_upright():
    board = _board(_outline(40, 5))
    assert free_space(board, "20,2.5", width=2, height=10)["places"][0]["size"] == {"width": 10, "height": 2}


def test_tracks_and_vias_are_named_and_there_is_a_place_without():
    bus = " ".join(f'(segment (start 0 {y}) (end 40 {y}) (width 0.2) (layer "F.Cu") (net "D{y}"))' for y in range(12, 19))
    board = _board(_outline(40, 30), bus, '(via (at 20 15) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "SDA"))')
    places = free_space(board, "20,15", width=1, height=1)["places"]
    assert places[0]["mm"] == 0 and places[0]["on_top_of"] == {"tracks": ["D15"], "vias": ["SDA"]}
    # The bus is 3 mm to each side, half a track and half of the box come on top.
    clear = [place for place in places if "on_top_of" not in place]
    assert clear[0]["mm"] == pytest.approx(3.6, abs=0.11) and places[-1] is clear[-1]
    # On the back only the via is there, and next to it is room.
    assert [place.get("on_top_of") for place in free_space(board, "20,15", width=1, height=1, side="back")["places"]] == [None] * 3


@pytest.mark.parametrize(("arguments", "message"), [
    ({"part": "C9"}, "no part 'C9' on the board"), ({"part": "U1"}, "cannot be placed near itself"), ({}, "Give part, or width and height"),
    ({"part": "No:Such"}, "'No:Such' was not found"), ({"width": 1, "height": 1, "side": "top"}, "front or back"),
])
def test_what_cannot_be_placed(arguments, message):
    with pytest.raises(KiCadError, match=message):
        free_space(_board(_part("U1", 10, 10)), "U1.1", **arguments)


# ---------------------------------------------------------------- stackup


_FOUR_LAYERS = (
    '(stackup (layer "F.Cu" (type "copper") (thickness 0.035)) '
    '(layer "dielectric 1" (type "prepreg") (thickness 0.1) (material "7628") (epsilon_r 4.4) (loss_tangent 0.02) '
    'addsublayer (thickness 0.1 locked) (material "1080") (epsilon_r 3.9)) '
    '(layer "In1.Cu" (type "copper") (thickness 0.0175)) (layer "dielectric 2" (type "core") (thickness 1.2) (epsilon_r 4.6)) '
    '(layer "B.Cu" (type "copper") (thickness 0.035)))'
)


def test_stackup():
    plane = (
        '(zone (net "GND") (layer "In1.Cu") (polygon (pts (xy 0 0) (xy 40 0) (xy 40 30) (xy 0 30))) '
        '(filled_polygon (layer "In1.Cu") (pts (xy 0 0) (xy 20 0) (xy 20 30) (xy 0 30))))'
    )
    found = stackup_of(_board(_outline(40, 30), plane, setup=_FOUR_LAYERS))
    assert found["thickness_mm"] == 1.6 and "note" not in found and "not_filled" not in found
    assert [layer["name"] for layer in found["layers"]] == ["F.Cu", "dielectric 1", "dielectric 1", "In1.Cu", "dielectric 2", "B.Cu"]
    assert found["layers"][1] == {
        "name": "dielectric 1", "type": "prepreg", "thickness_mm": 0.1, "material": "7628", "epsilon_r": 4.4, "loss_tangent": 0.02,
    }
    assert found["layers"][3]["areas"] == [{"net": "GND", "percent_of_board": 50}]
    # Two layers on top of each other: 0.2 / (0.1 / 4.4 + 0.1 / 3.9)
    assert found["between_copper"] == [
        {"from": "F.Cu", "to": "In1.Cu", "mm": 0.2, "epsilon_r": 4.13}, {"from": "In1.Cu", "to": "B.Cu", "mm": 1.2, "epsilon_r": 4.6},
    ]


def test_what_a_stackup_does_not_say():
    assert "has no stackup" in stackup_of(_board())["note"] and "between_copper" not in stackup_of(_board())
    equal = _FOUR_LAYERS.replace("(thickness 1.2)", "(thickness 0.2)")
    assert "as KiCad sets a new board" in stackup_of(_board(setup=equal))["note"]
    unfilled = '(zone (net "GND") (layers "F&B.Cu") (polygon (pts (xy 0 0) (xy 40 0) (xy 40 30) (xy 0 30))))'
    found = stackup_of(_board(_outline(40, 30), unfilled))
    assert "not filled" in found["not_filled"] and [layer["areas"][0]["percent_of_board"] for layer in found["layers"]] == [100, 100]


# ----------------------------------------------------------------- drafts


@pytest.mark.kicad
def test_parts_are_placed_near_pins_one_after_the_other(tmp_path):
    shutil.copytree(REFERENCE, tmp_path / "kicad11")
    path = tmp_path / "kicad11" / "kicad11.kicad_pcb"
    capacitor = {"action": "add_footprint", "lib_id": "Capacitor_SMD:C_0402_1005Metric", "near": "U1.1"}
    draft = drafts.make(str(path), [
        {"action": "add_outline", "x": -20, "y": -20, "width": 160, "height": 160},
        {**capacitor, "reference": "C91", "side": "back", "rotation": 90}, {**capacitor, "reference": "C92"}, {**capacitor, "reference": "C93"},
    ])
    assert not [issue for issue in draft.new_issues if "ourtyard" in issue.message]
    assert " mm from U1.1" in draft.to_dict()["changes"][1]
    drafts.place(draft.id)
    board = PCBBoard.load(path)
    placed = {part["reference"]: part for part in nearby(board, "U1", 5)["parts"]}
    assert placed["C91"]["side"] == "back" and placed["C92"]["side"] == placed["C93"]["side"] == "front"
    assert board.get_footprint("C91").position.angle == 90
    # The second one kept clear of the first.
    assert nearby(board, "C92", 20)["parts"][0]["gap_mm"] >= 0
    assert placed["C92"]["position"] != placed["C93"]["position"]


@pytest.mark.kicad
@pytest.mark.parametrize("change", [{"near": "U1.1", "x": 3}, {"near": "U99"}, {}])
def test_near_is_checked(tmp_path, change):
    shutil.copytree(REFERENCE, tmp_path / "kicad11")
    with pytest.raises(KiCadError, match="not both|no part 'U99'|Nothing to change"):
        drafts.make(str(tmp_path / "kicad11" / "kicad11.kicad_pcb"), [{"action": "move_footprint", "reference": "R2", **change}])
