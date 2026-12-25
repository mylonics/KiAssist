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
    monkeypatch.setattr(PCBBoard, "from_text", classmethod(lambda cls, text: found.append(text) or real(cls, text)))
    boards._boards.clear()
    return found


def test_questions_about_one_board_read_it_once(reads, tmp_path):
    copy = shutil.copy(BOARD, tmp_path / "copy.kicad_pcb")
    with ThreadPoolExecutor(4) as pool:
        found = list(pool.map(read_board, [BOARD, BOARD, copy, copy]))
    assert len(reads) == 1 and all(board is found[0] for board in found)
    assert found[0] == PCBBoard.load(BOARD)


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
