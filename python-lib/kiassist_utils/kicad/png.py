"""Cut a part out of a PNG and draw frames on it.

``kicad-cli`` always draws a whole page.  A model needs the part that changed,
large enough to read, and KiAssist brings no library for pictures.
"""

from __future__ import annotations

import base64
import struct
import zlib
from typing import Iterable, List, Tuple

_SIGNATURE = b"\x89PNG\r\n\x1a\n"
#: Bytes per pixel by colour type, for 8 bits per channel.
_CHANNELS = {0: 1, 2: 3, 4: 2, 6: 4}

#: left, top, right, bottom in pixels
Area = Tuple[int, int, int, int]
Color = Tuple[int, int, int]


def data_url(png: bytes) -> str:
    """Return a picture as a ``data:`` URL, for a window or a model."""
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def png_size(png: bytes) -> Tuple[int, int]:
    """Return the width and height of a picture in pixels."""
    if png[:8] != _SIGNATURE:
        raise ValueError("not a PNG")
    return struct.unpack(">II", png[16:24])


def _chunks(png: bytes) -> Iterable[Tuple[bytes, bytes]]:
    position = 8
    while position + 8 <= len(png):
        length, name = struct.unpack(">I4s", png[position:position + 8])
        yield name, png[position + 8:position + 8 + length]
        position += length + 12


def _unfilter(kind: int, row: bytearray, above: bytes, channels: int) -> bytes:
    """Undo the filter that a row was stored with."""
    if kind == 0:
        return bytes(row)
    if kind == 2:  # by far the most common, and mostly without any difference
        return bytes(above) if not any(row) else bytes((a + b) & 255 for a, b in zip(row, above))
    if kind == 1:
        for i in range(channels, len(row)):
            row[i] = (row[i] + row[i - channels]) & 255
    elif kind == 3:
        for i in range(len(row)):
            left = row[i - channels] if i >= channels else 0
            row[i] = (row[i] + ((left + above[i]) >> 1)) & 255
    elif kind == 4:
        for i in range(min(channels, len(row))):
            row[i] = (row[i] + above[i]) & 255
        for i in range(channels, len(row)):
            left, up, corner = row[i - channels], above[i], above[i - channels]
            if left == up == corner:
                row[i] = (row[i] + left) & 255
                continue
            estimate = left + up - corner
            by_left, by_up, by_corner = abs(estimate - left), abs(estimate - up), abs(estimate - corner)
            nearest = left if by_left <= by_up and by_left <= by_corner else up if by_up <= by_corner else corner
            row[i] = (row[i] + nearest) & 255
    else:
        raise ValueError(f"unknown PNG filter {kind}")
    return bytes(row)


def _frame(rows: List[bytearray], area: Area, color: bytes, thickness: int) -> None:
    """Draw a frame around *area* into the rows, where it is inside them."""
    channels, height = len(color), len(rows)
    width = len(rows[0]) // channels
    left, top, right, bottom = (max(0, min(limit - 1, value)) for value, limit in zip(area, (width, height, width, height)))
    for step in range(thickness):
        for y in {min(top + step, bottom), max(bottom - step, top)}:
            rows[y][left * channels:(right + 1) * channels] = color * (right - left + 1)
        for x in {min(left + step, right), max(right - step, left)}:
            for y in range(top, bottom + 1):
                rows[y][x * channels:(x + 1) * channels] = color


def cut_png(png: bytes, area: Area, frames: Iterable[Tuple[Area, Color]] = (), thickness: int = 3) -> bytes:
    """Return the part of *png* inside *area*, with coloured *frames*.

    All positions are pixels of the whole picture.  Pictures of a kind this
    does not know come back whole and without frames.
    """
    width, height = png_size(png)
    depth, color_type, _, _, interlaced = struct.unpack(">BBBBB", png[24:29])
    channels = _CHANNELS.get(color_type)
    if depth != 8 or channels is None or interlaced:
        return png
    left, top, right, bottom = area
    left, top = max(0, min(left, width - 1)), max(0, min(top, height - 1))
    right, bottom = max(left + 1, min(right, width)), max(top + 1, min(bottom, height))

    data = zlib.decompress(b"".join(content for name, content in _chunks(png) if name == b"IDAT"))
    size = width * channels
    above, rows = bytes(size), []
    for y in range(bottom):  # a row builds on the one above it
        start = y * (size + 1)
        above = _unfilter(data[start], bytearray(data[start + 1:start + 1 + size]), above, channels)
        if y >= top:
            rows.append(bytearray(above[left * channels:right * channels]))
    for box, (red, green, blue) in frames:
        color = {
            1: bytes([(red + green + blue) // 3]), 2: bytes([(red + green + blue) // 3, 255]),
            3: bytes([red, green, blue]), 4: bytes([red, green, blue, 255]),
        }[channels]
        if box[2] > left and box[0] < right and box[3] > top and box[1] < bottom:
            _frame(rows, (box[0] - left, box[1] - top, box[2] - left, box[3] - top), color, thickness)

    def chunk(name: bytes, content: bytes) -> bytes:
        return struct.pack(">I", len(content)) + name + content + struct.pack(">I", zlib.crc32(name + content))

    header = struct.pack(">IIBBBBB", right - left, bottom - top, 8, color_type, 0, 0, 0)
    return b"".join([
        _SIGNATURE, chunk(b"IHDR", header),
        chunk(b"IDAT", zlib.compress(b"".join(b"\0" + bytes(row) for row in rows), 6)), chunk(b"IEND", b""),
    ])
