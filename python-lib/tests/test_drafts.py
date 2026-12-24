"""What a draft says about its nets, and drafts that are kept on disk."""

from __future__ import annotations

import struct
import zlib

import pytest

from kiassist_utils.kicad import saved_drafts
from kiassist_utils.kicad.drafts import DraftStore, _not_announced
from kiassist_utils.kicad.png import cut_png, png_size
from kiassist_utils.kicad.session import KiCadError

BEFORE = {
    ("U1", "1"): "+3V3", ("U1", "2"): "/SDA", ("U1", "3"): "Net-(U1-FB)", ("U1", "4"): "",
    ("U2", "1"): "+3V3", ("U2", "2"): "/SDA", ("R1", "1"): "Net-(U1-FB)", ("R1", "2"): "GND",
}


@pytest.mark.parametrize("after, nets, surprises", [
    # Unchanged, and values only.
    ({}, [], []),
    # A pull-up on two nets that are there.
    ({("R9", "1"): "+3V3", ("R9", "2"): "/SDA"}, ["+3V3", "SDA"], []),
    ({("R9", "1"): "+3V3", ("R9", "2"): "/SDA"}, ["sda"], ["R9.1 from not connected to +3V3"]),
    # New nets: KiCad's own names are fine, others have to be announced.
    ({("U1", "4"): "Net-(U1-EN)", ("R9", "1"): "Net-(U1-EN)"}, [], []),
    ({("U1", "4"): "/EN", ("R9", "1"): "/EN"}, [], ["R9.1 from not connected to /EN", "U1.4 from not connected to /EN"]),
    ({("U1", "4"): "/EN", ("R9", "1"): "/EN"}, ["EN"], []),
    # A net that only gets another name.
    ({("U1", "3"): "/FB", ("R1", "1"): "/FB"}, ["FB"], []),
    ({("U1", "3"): "/FB", ("R1", "1"): "/FB"}, [], ["R1.1 from Net-(U1-FB) to /FB", "U1.3 from Net-(U1-FB) to /FB"]),
    # Two nets that become one.
    ({("U1", "2"): "+3V3", ("U2", "2"): "+3V3"}, ["+3V3"], ["U1.2 from /SDA to +3V3", "U2.2 from /SDA to +3V3"]),
    # A pin that is taken off.
    ({("U2", "2"): ""}, ["SDA"], []),
    ({("U2", "2"): "unconnected-(U2-2)"}, [], ["U2.2 from /SDA to not connected"]),
])


def test_nets_that_change_without_being_named(after, nets, surprises):
    assert _not_announced(BEFORE, {**BEFORE, **after}, nets) == surprises


def test_removing_a_part_changes_its_nets():
    after = {pin: net for pin, net in BEFORE.items() if pin[0] != "U2"}
    assert _not_announced(BEFORE, after, ["SDA"]) == ["U2.1 from +3V3 to not connected"]


@pytest.mark.parametrize("draft_id", ["d1", "nope", "../../config", ""])
def test_unknown_drafts(draft_id):
    with pytest.raises(KiCadError, match="There is no draft"):
        DraftStore().get(draft_id)


def test_a_broken_file_is_no_draft(tmp_path):
    folder = saved_drafts._folder()
    folder.mkdir(parents=True)
    (folder / "dabc123.zip").write_bytes(b"nothing")
    assert saved_drafts.load("dabc123") is None


class TestCutPng:
    """A picture of 4 x 3 pixels, each with its position as colour."""

    @staticmethod
    def _png(kind: int = 0) -> bytes:
        def chunk(name: bytes, content: bytes) -> bytes:
            return struct.pack(">I", len(content)) + name + content + struct.pack(">I", zlib.crc32(name + content))

        rows, above = b"", bytes(12)
        for y in range(3):
            row = bytes(value for x in range(4) for value in (x * 10, y * 10, 7))
            filtered = bytes((a - b) & 255 for a, b in zip(row, above)) if kind == 2 else row
            rows, above = rows + bytes([kind]) + filtered, row
        header = struct.pack(">IIBBBBB", 4, 3, 8, 2, 0, 0, 0)
        return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")

    @staticmethod
    def _pixels(png: bytes) -> list:
        width, height = png_size(png)
        start = png.index(b"IDAT")
        length, = struct.unpack(">I", png[start - 4:start])
        data = zlib.decompress(png[start + 4:start + 4 + length])
        size = width * 3 + 1
        return [[tuple(data[y * size + 1 + x * 3:y * size + 4 + x * 3]) for x in range(width)] for y in range(height)]

    @pytest.mark.parametrize("kind", [0, 2])
    def test_the_part_that_was_asked_for(self, kind):
        cut = cut_png(self._png(kind), (1, 1, 3, 3))
        assert png_size(cut) == (2, 2)
        assert self._pixels(cut) == [[(10, 10, 7), (20, 10, 7)], [(10, 20, 7), (20, 20, 7)]]

    def test_frames_and_areas_beside_the_picture(self):
        cut = cut_png(self._png(), (-5, -5, 50, 50), [((1, 0, 2, 2), (255, 0, 0))], thickness=1)
        pixels = self._pixels(cut)
        assert png_size(cut) == (4, 3)
        assert pixels[0][1] == (255, 0, 0) and pixels[0][0] == (0, 0, 7)

    def test_something_else(self):
        with pytest.raises(ValueError, match="not a PNG"):
            cut_png(b"GIF89a", (0, 0, 1, 1))
