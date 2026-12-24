"""Tests for the board reader."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiassist_utils.kicad_parser.pcb import PCBBoard
from kiassist_utils.kicad_parser.sexpr import parse

FIXTURES = Path(__file__).parent / "fixtures"
#: Written by KiCad 8, which refers to nets by number.
KICAD8_PCB = FIXTURES / "test_pcb.kicad_pcb"
#: Written by KiCad 11, with KiCad's own answers next to it (make_kicad11.py).
KICAD11_PCB = FIXTURES / "kicad11" / "kicad11.kicad_pcb"


class TestKiCad8Board:
    @pytest.fixture
    def board(self):
        return PCBBoard.load(KICAD8_PCB)

    def test_header(self, board):
        assert (board.version, board.generator) == (20231120, "pcbnew")

    def test_copper_layers(self, board):
        assert board.layers == ["F.Cu", "B.Cu"]

    def test_nets(self, board):
        assert board.nets == ["GND", "VCC"]

    def test_footprint(self, board):
        [part] = board.footprints
        assert (part.reference, part.value, part.layer) == ("R1", "10k", "F.Cu")
        assert (part.position.x, part.position.y) == (100, 100)
        assert [(pad.number, pad.net, pad.position.x) for pad in part.pads] == [
            ("1", "VCC", 98.9125), ("2", "GND", 101.0875),
        ]

    def test_track(self, board):
        [track] = board.tracks
        assert (track.net, track.layer, track.width, track.end.x) == ("VCC", "F.Cu", 0.25, 110)

    def test_get_footprint(self, board):
        assert board.get_footprint("R1") is board.footprints[0]
        assert board.get_footprint("R99") is None


class TestAgainstKiCad:
    """The reader must agree with KiCad about its own file."""

    @pytest.fixture
    def board(self):
        return PCBBoard.load(KICAD11_PCB)

    def test_file_format(self, board):
        assert board.version == 20261031

    def test_pads(self, board):
        """Covers rotated parts, and parts on the back."""
        answers = json.loads(KICAD11_PCB.with_suffix(".json").read_text())["pads"]
        ours = {
            f"{part.reference}/{pad.number}": [round(pad.position.x, 4), round(pad.position.y, 4), pad.net]
            for part in board.footprints for pad in part.pads
        }
        assert ours.keys() == answers.keys()
        for key, (x, y, net) in answers.items():
            assert ours[key][:2] == pytest.approx([x, y], abs=2e-4), key
            assert ours[key][2] == net, key

    def test_sides(self, board):
        assert {part.reference for part in board.footprints if part.layer == "B.Cu"} == {"D1", "Q1"}

    def test_track_has_the_name_of_its_net(self, board):
        assert {track.net for track in board.tracks} == {"Net-(R1-Pad1)"}


class TestShapes:
    """What a part covers, which KiCad 11 writes in another way than the versions before it."""

    def _module(self, place: str, area: str) -> PCBBoard:
        return PCBBoard._from_tree(parse(
            f'(kicad_pcb (footprint "a:b" (layer "F.Cu") {place} (property "Reference" "U1") '
            '(fp_line (start -2 -1) (end 2 -1) (layer "F.CrtYd")) (fp_line (start 2 -1) (end 2 1) (layer "F.CrtYd")) '
            '(fp_arc (start 2 1) (mid 0 3) (end -2 1) (layer "F.CrtYd")) (fp_line (start -2 1) (end -2 -1) (layer "F.CrtYd")) '
            '(pad "1" smd rect (at -2 0 90) (size 1 0.5) (layers "F.Cu")) '
            f'(zone (net 0) (layers "F.Cu" "B.Cu") (keepout (tracks not_allowed) (copperpour allowed)) (polygon (pts {area})))))'
        ))

    def test_courtyard_and_keepout(self):
        # Both are what KiCad makes of one and the same board.
        old = self._module("(at 100 100 90)", "(xy 101 101) (xy 105 101) (xy 105 110) (xy 101 110)")
        new = self._module("(transform (translate 100 100) (rotate 90) (scale 1 1))", "(xy -1 1) (xy -1 5) (xy -10 5) (xy -10 1)")
        for board in (old, new):
            [zone], [part] = board.zones, board.footprints
            assert set(zone.outline[0]) == {(101, 101), (105, 101), (105, 110), (101, 110)}
            assert zone.forbids == {"tracks"} and zone.on("B.Cu") and not zone.on("In1.Cu") and board.poured == []
            assert part.size() == (4, 4) and part.has_courtyard
            points = [point for path in part.courtyard["F"] for point in path]
            assert min(x for x, _ in points) == 99 and max(x for x, _ in points) == pytest.approx(103)

    def test_a_part_without_a_courtyard(self):
        board = PCBBoard._from_tree(parse(
            '(kicad_pcb (footprint "a:b" (layer "B.Cu") (at 10 10 45) (property "Reference" "R1") '
            '(pad "1" smd rect (at -1 0 45) (size 1 1) (layers "B.Cu")) (pad "2" smd rect (at 1 0 45) (size 1 1) (layers "B.Cu"))))'
        ))
        [part] = board.footprints
        assert not part.has_courtyard and list(part.courtyard) == ["B"] and part.size() == (3.5, 1.5)


class TestInvalidFiles:
    def test_missing(self):
        with pytest.raises(FileNotFoundError):
            PCBBoard.load("/nonexistent/board.kicad_pcb")

    def test_not_a_board(self, tmp_path):
        path = tmp_path / "x.kicad_pcb"
        path.write_text("(kicad_sch (version 1))")
        with pytest.raises(ValueError):
            PCBBoard.load(path)
