"""Tests for the board reader."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiassist_utils.kicad_parser.pcb import PCBBoard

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


class TestInvalidFiles:
    def test_missing(self):
        with pytest.raises(FileNotFoundError):
            PCBBoard.load("/nonexistent/board.kicad_pcb")

    def test_not_a_board(self, tmp_path):
        path = tmp_path / "x.kicad_pcb"
        path.write_text("(kicad_sch (version 1))")
        with pytest.raises(ValueError):
            PCBBoard.load(path)
