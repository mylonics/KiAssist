"""Boards that are only read once."""

from __future__ import annotations

import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from kiassist_utils.kicad import boards
from kiassist_utils.kicad.boards import board_of, read_board
from kiassist_utils.kicad_parser.pcb import PCBBoard

BOARD = Path(__file__).parent / "fixtures" / "kicad11" / "kicad11.kicad_pcb"


@pytest.fixture
def reads(monkeypatch) -> list:
    """The boards that were really read."""
    found: list = []
    real = PCBBoard.from_text.__func__
    monkeypatch.setattr(
        PCBBoard, "from_text", classmethod(lambda cls, text, fills=True: found.append(text) or real(cls, text, fills)),
    )
    boards._boards.clear()
    return found


def test_questions_about_one_board_read_it_once(reads, tmp_path):
    copy = shutil.copy(BOARD, tmp_path / "copy.kicad_pcb")
    with ThreadPoolExecutor(4) as pool:
        found = list(pool.map(read_board, [BOARD, BOARD, copy, copy]))
    assert len(reads) == 1 and all(board is found[0] for board in found)
    assert found[0] == PCBBoard.from_text(BOARD.read_text(encoding="utf-8"), fills=False)


def test_a_changed_board_is_read_again(reads):
    first = BOARD.read_bytes()
    second, third = (first.replace(b"R2", name) for name in (b"R7", b"R8"))
    board_of(first)
    assert board_of(second).get_footprint("R7") and len(reads) == 2
    board_of(first)
    assert len(reads) == 2
    board_of(third)  # takes the place of the one that was not used for the longest time
    board_of(first)
    assert len(reads) == 3
    board_of(second)
    assert len(reads) == 4


def test_what_is_not_a_board(reads):
    with pytest.raises(ValueError, match="Not a valid KiCad PCB"):
        board_of(b"(kicad_sch)")
    assert not boards._boards


def test_fills_are_only_read_for_those_who_ask(reads):
    content = FILLED.encode()
    without = board_of(content)
    assert [zone.filled for zone in without.zones] == [None, None]
    whole = board_of(content, fills=True)
    assert [zone.filled for zone in whole.zones] == [{"F.Cu": 51.0}, {"B.Cu": 100.0}] and len(reads) == 2
    # One that knows more is good for everybody.
    assert board_of(content, fills=True) is whole and len(reads) == 2
    assert board_of(content) is whole
    for zone in whole.zones:
        zone.filled = None
    assert without == whole


def test_fills_in_a_file_that_kicad_did_not_write():
    """Without the line ends of KiCad nothing is left out by mistake."""
    flat = " ".join(FILLED.split())
    board = PCBBoard.from_text(flat, fills=False)
    assert [zone.net for zone in board.zones] == ["GND", "VCC"] and board.zones[0].filled is None
    assert PCBBoard.from_text(flat) == PCBBoard.from_text(FILLED)
    broken = FILLED.replace("\n\t\t)\n\t)", ")\n\t)")
    assert [zone.net for zone in PCBBoard.from_text(broken, fills=False).zones] == ["GND", "VCC"]


def _polygon(tag: str, layer: str, *corners: str) -> str:
    points = "".join(f"\n\t\t\t\t(xy {corner})" for corner in corners)
    return f"\n\t\t({tag}{layer and f'\n\t\t\t(layer \"{layer}\")'}\n\t\t\t(pts{points}\n\t\t\t)\n\t\t)"


def _zone(net: str, layer: str, *fills: str) -> str:
    outline = _polygon("polygon", "", "0 0", "10 0", "10 10", "0 10")
    return f'\n\t(zone\n\t\t(net "{net}")\n\t\t(layer "{layer}"){outline}{"".join(fills)}\n\t)'


#: Two zones, one of them filled in two pieces, and a file inside the board.
FILLED = "".join([
    "(kicad_pcb\n\t(version 20260206)\n\t(embedded_files\n\t\t(file\n\t\t\t(name \"a.step\")\n\t\t\t(data |KLUv/WA=|)\n\t\t)\n\t)",
    _zone("GND", "F.Cu", _polygon("filled_polygon", "F.Cu", "0 0", "5 0", "5 10", "0 10"),
          _polygon("filled_polygon", "F.Cu", "6 0", "7 0", "7 1", "6 1")),
    _zone("VCC", "B.Cu", _polygon("filled_polygon", "B.Cu", "0 0", "10 0", "10 10", "0 10")),
    "\n)\n",
])
