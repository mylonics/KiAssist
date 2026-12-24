"""The layout of one copy of a sheet given to the others, by the real KiCad 11 without a window."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Tuple

import pytest

from kiassist_utils.kicad.board_edits import BoardEditor
from kiassist_utils.kicad.changeset import apply_changes, compare, take_snapshot
from kiassist_utils.kicad.repeat_layout import repeat_layout
from kiassist_utils.kicad.schematic_edits import EditError
from kiassist_utils.kicad.session import windowless

pytestmark = pytest.mark.kicad

_PADS = {"R": [("1", -1, 0), ("2", 1, 0)], "U": [("1", -2, -1), ("2", -2, 1), ("3", 2, 0)]}


def _id(kind: str, number: int) -> str:
    return f"{kind * 8}-0000-4000-8000-{number:012d}"


def _part(channel: int, name: str, x: float, y: float, nets: List[str], sheet: str) -> str:
    """Return a part of the sheet *sheet*, whose symbol has the same id in every channel."""
    number = int(name[1:])
    pads = "".join(
        f'(pad "{pad}" smd rect (at {px} {py}) (size 1 0.6) (layers "F.Cu" "F.Mask") (net "{net}") '
        f'(uuid "{_id("d", channel * 1000 + number * 10 + i)}"))'
        for i, ((pad, px, py), net) in enumerate(zip(_PADS[name[0]], nets))
    )
    symbol = _id("a" if name[0] == "R" else "e", number)
    if name == "R2":
        symbol, sheet = f"{_id('7', 1)}/{symbol}", f"{sheet}Filter/"
    return (
        f'(footprint "Test:{name[0]}" (layer "F.Cu") (uuid "{_id("c", channel * 100 + ord(name[0]) + number)}") '
        f'(at {x} {y}) (property "Reference" "{name[0]}{channel}0{number}" (at 0 -2 0) (layer "F.SilkS") '
        f'(uuid "{_id("f", channel * 1000 + ord(name[0]) + number)}")) '
        f'(path "/{_id("b", channel)}/{symbol}") (sheetname "{sheet}") (sheetfile "channel.kicad_sch") '
        f"(attr smd) {pads})"
    )


@pytest.fixture
def board_file(tmp_path: Path) -> Path:
    """Three uses of a sheet with U1 and R1, and R2 on a sheet below.  The first is laid out."""
    parts = []
    for channel, (x, y) in enumerate(((100, 100), (100, 130), (140, 130)), 1):
        sheet = f"/Ch{channel}/"
        apart = 1 if channel == 1 else 2
        parts += [
            _part(channel, "U1", x, y, [f"{sheet}IN", "GND", f"{sheet}OUT"], sheet),
            _part(channel, "R1", x + 6 * apart, y, [f"{sheet}OUT", "GND"], sheet),
            _part(channel, "R2", x, y - 4 * apart, [f"{sheet}IN", f"{sheet}OUT"], sheet),
        ]
    tracks = "".join(
        f'(segment (start {a}) (end {b}) (width {width}) (layer "F.Cu") (net "{net}") (uuid "{_id("9", i)}"))'
        for i, (a, b, width, net) in enumerate((
            ("102 100", "105 100", 0.3, "/Ch1/OUT"), ("98 99", "99 96", 0.2, "/Ch1/IN"),
            ("98 101", "98 102", 0.2, "GND"), ("107 100", "120 100", 0.2, "GND"),
            ("140 130", "141 131", 0.2, "/Ch3/IN"),
        ))
    )
    board = tmp_path / "channels.kicad_pcb"
    board.write_text(
        '(kicad_pcb (version 20260206) (generator "pcbnew") (generator_version "10.0") (general (thickness 1.6)) '
        '(paper "A4") (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (5 "F.SilkS" user) (7 "B.SilkS" user) '
        '(1 "F.Mask" user) (3 "B.Mask" user) (25 "Edge.Cuts" user)) '
        f'{"".join(parts)}{tracks}(via (at 98 102) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND") '
        f'(uuid "{_id("8", 1)}")))', encoding="utf-8",
    )
    board.with_suffix(".kicad_pro").write_text("{}", encoding="utf-8")
    return board


def _pads(board: Any, channel: int, dx: float = 0, dy: float = 0) -> Dict[Tuple[str, str], Tuple[float, float]]:
    return {
        (part.reference_field.text.value[0] + part.reference_field.text.value[-1], pad.number):
            (round(pad.position.x / 1e6 - dx, 3), round(pad.position.y / 1e6 - dy, 3))
        for part in board.get_footprints() if part.reference_field.text.value[1] == str(channel)
        for pad in part.definition.pads
    }


def _copper(board: Any) -> Counter:
    return Counter(item.net.name for item in [*board.get_tracks(), *board.get_vias()])


def test_every_other_channel(board_file):
    with windowless(board_file) as kicad:
        board, notes = kicad.get_board(), []
        before = take_snapshot(board)
        assert repeat_layout(board, "Ch1", dx=0, dy=15, notes=notes) == (
            "Repeat the layout of /Ch1/ for /Ch2/, /Ch3/, 0, 15 mm apart: 3 parts, 3 tracks and 1 via each"
        )
        assert notes == ["1 track from the parts of /Ch1/ to parts outside not repeated."]
        assert _pads(board, 1) == _pads(board, 2, dy=15) == _pads(board, 3, dy=30)
        copper = _copper(board)
        assert copper == {"GND": 7, **{f"/Ch{n}/{net}": 1 for n in (1, 2, 3) for net in ("IN", "OUT")}}
        assert {track.width for track in board.get_tracks() if track.net.name == "/Ch3/OUT"} == {300_000}

        done = take_snapshot(board)
        changes = compare(before, done)
        repeat_layout(board, "/Ch1/", dx=0, dy=15)
        assert not compare(done, take_snapshot(board))
        repeat_layout(board, "/Ch1/", dx=0, dy=20)
        assert _copper(board) == copper  # nothing is left at the places before

    with windowless(board_file) as kicad:
        board = kicad.get_board()
        apply_changes(board, changes, "test")
        assert _pads(board, 1) == _pads(board, 3, dy=30) and _copper(board) == copper


def test_around_the_largest_part(board_file):
    with windowless(board_file) as kicad:
        board = kicad.get_board()
        BoardEditor(board).run([{"action": "move_footprint", "reference": "U201", "rotation": 90}])
        repeat_layout(board, "/Ch1/", ["/Ch2/"])
        parts = {part.reference_field.text.value: part for part in board.get_footprints()}
        assert (parts["U201"].position.x, parts["U201"].position.y) == (100_000_000, 130_000_000)
        # 6 mm to the right of the part is 6 mm above it after a quarter turn to the left.
        assert (parts["R201"].position.x, parts["R201"].position.y) == (100_000_000, 124_000_000)
        assert parts["R201"].orientation.degrees == pytest.approx(90)
        [track] = [track for track in board.get_tracks() if track.net.name == "/Ch2/OUT"]
        assert (track.start.x, track.start.y, track.end.x, track.end.y) == (100e6, 128e6, 100e6, 125e6)
        assert parts["R301"].position.x == 152_000_000  # was not asked for


def test_refusals(board_file):
    with windowless(board_file) as kicad:
        board = kicad.get_board()
        for arguments, message in (
            (("/Ch9/",), "no sheet '/Ch9/' with parts on the board. Sheets: /Ch1/, /Ch1/Filter/, /Ch2/"),
            (("/Ch1/", ["/Ch1/"]), "a copy of itself"), (("/Ch1/", "/Ch2/"), "must be a list"),
        ):
            with pytest.raises(EditError, match=message):
                repeat_layout(board, *arguments)

        parts = {part.reference_field.text.value: part for part in board.get_footprints()}
        parts["R302"].locked = True
        board.update_items(parts["R302"])
        with pytest.raises(EditError, match="R302: locked"):
            repeat_layout(board, "/Ch1/")
        board.remove_items(parts["R201"])
        with pytest.raises(EditError, match="/Ch2/ does not have the same parts as /Ch1/: R101"):
            repeat_layout(board, "/Ch1/", ["/Ch2/"])
