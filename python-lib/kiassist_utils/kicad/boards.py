"""Boards that were read before.

A large board takes seconds to read, and questions about one come in a row, some
of them at the same time.  So the last ones are kept, by what is in their file:
a board that changed is always read again.
"""

from __future__ import annotations

import hashlib
import os
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Tuple

from ..kicad_parser.pcb import PCBBoard

__all__ = ["board_of", "read_board"]

#: Enough for a board before and after a change.
_KEPT = 2

_boards: "OrderedDict[Tuple[bytes, bool], PCBBoard]" = OrderedDict()
#: Tools that run at the same time mostly want the same board.  The first reads it, the others wait for it.
_reading = threading.Lock()


def board_of(content: bytes, fills: bool = False) -> PCBBoard:
    """Return the board that a ``.kicad_pcb`` file with this *content* describes.

    Everyone gets the same one, so it must not be changed.  Only with *fills*
    it knows how much copper there is in each zone, which takes longer.

    Raises:
        ValueError: This is not a KiCad board.
    """
    key = hashlib.sha256(content).digest()
    with _reading:
        known = next((k for k in ((key, True), (key, fills)) if k in _boards), None)
        if known is None:
            board = _boards[key, fills] = PCBBoard.from_text(content.decode("utf-8"), fills)
            while len(_boards) > _KEPT:
                _boards.popitem(last=False)
            return board
        _boards.move_to_end(known)
        return _boards[known]


def read_board(path: str | os.PathLike, fills: bool = False) -> PCBBoard:
    """Return the board in the file at *path*, see :func:`board_of`.

    Raises:
        OSError: The file cannot be read.
        ValueError: It is not a KiCad board.
    """
    return board_of(Path(path).read_bytes(), fills)
