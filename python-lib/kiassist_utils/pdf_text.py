"""Reads the text of a PDF, with its columns, and draws single pages.

This runs as a process of its own (see :mod:`.datasheets`): PDFs come from the
internet, and a broken one may hang or crash the library that reads it.

    python pdf_text.py text IN.pdf OUT.jsonl
    python pdf_text.py picture IN.pdf OUT.png PAGE DPI [PLACES.json]

``text`` writes one line of JSON for the document and one for each page, so
that what was read before a crash is not lost.  ``PLACES.json`` says where the
lines of that text are on the page.

The library gives every character with its place.  Its own text order drops the
gaps between columns, and in a table with empty cells nobody could then tell a
typical value from a maximum.  So the lines are put together here.
"""

from __future__ import annotations

import ctypes
import json
import math
import re
import struct
import sys
import zlib
from collections import Counter
from dataclasses import dataclass
from statistics import median
from typing import Any, Dict, Iterator, List, Optional, Sequence, TextIO, Tuple

#: Fewer readable characters than this on a page are a page number or a logo.
_LITTLE_TEXT = 40
_WIDEST_LINE = 260
#: Millimetres of a point.
_MM = 25.4 / 72

#: What the font "Symbol" shows.  It often comes without saying so, or as the
#: letter on the same key: a "1mF" that everybody sees as 1µF.
_SYMBOL = dict(zip(
    range(0xF020, 0xF07F),
    " !∀#∃%&∍()∗+,−./0123456789:;<=>?≅ΑΒΧΔΕΦΓΗΙϑΚΛΜΝΟΠΘΡΣΤΥςΩΞΨΖ[∴]⊥_‾αβχδεφγηιϕκλμνοπθρστυϖωξψζ{|}∼",
))
_SYMBOL.update(zip(range(0xF0A1, 0xF0AF), "ϒ′≤⁄∞ƒ♣♦♥♠↔←↑→"))
_SYMBOL.update(zip(range(0xF0AF, 0xF0BD), "↓°±″≥×∝∂•÷≠≡≈…"))
_SYMBOL.update({
    0xF06D: "\u00b5", 0xF0A7: "•", 0xF0A8: "□", 0xF0D2: "®", 0xF0D3: "©", 0xF0D4: "™", 0xF0D6: "√", 0xF0D7: "⋅",
    0xF0E2: "®", 0xF0E3: "©",
})
_SYMBOL_FONT = re.compile(rb"(?:.*\+)?Symbol(?:MT|PS|PSMT|Std|Neu)?(?:[,-].*)?")
#: Characters with several codes, and several characters with one.
_USUAL = {
    0x3BC: "\u00b5", 0x2126: "\u03a9", 0x2206: "\u0394", 0xFB00: "ff", 0xFB01: "fi", 0xFB02: "fl", 0xFB03: "ffi",
    0xFB04: "ffl", 0xA0: " ", 0xAD: "-", 0x02: "-",
}
#: Characters that show nothing, or turn the direction of the text around them.
_HIDDEN = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")


@dataclass
class _Piece:
    """Characters next to each other in the same size."""

    text: str
    left: float
    right: float
    base: float  #: height of the baseline, up is more
    size: float

    @property
    def width(self) -> float:
        return self.right - self.left


Line = List[_Piece]  #: from left to right


# ------------------------------------------------------------- characters


def _character(code: int, font: bytes) -> str:
    """Return what a character shows, ``""`` for nothing and ``\\ufffd`` when that is not known."""
    if 0x41 <= code < 0x7B and _SYMBOL_FONT.fullmatch(font):
        code += 0xF000
    if code in _SYMBOL:
        return "•" if b"ingdings" in font else _SYMBOL[code]
    if code in _USUAL:
        return _USUAL[code]
    if code < 0x20 or 0x7F <= code < 0xA0:
        return " " if code in (9, 10, 13) else "\ufffd"
    if 0xE000 <= code < 0xF900 or 0xD800 <= code < 0xE000:
        return "\ufffd"
    return chr(code)


def _characters(textpage: Any) -> Iterator[Tuple[str, float, float, float, float, float]]:
    """Yield text, left, right, baseline, size and angle of each character."""
    import pypdfium2.raw as pdfium

    box = pdfium.FS_RECTF()
    x, y, flags = ctypes.c_double(), ctypes.c_double(), ctypes.c_int()
    font = ctypes.create_string_buffer(128)
    for index in range(pdfium.FPDFText_CountChars(textpage)):
        if not pdfium.FPDFText_GetFontInfo(textpage, index, font, len(font), flags):
            font.value = b""
        text = _character(pdfium.FPDFText_GetUnicode(textpage, index), font.value)
        if not text or not pdfium.FPDFText_GetLooseCharBox(textpage, index, box):
            continue
        pdfium.FPDFText_GetCharOrigin(textpage, index, x, y)
        turn = round(math.degrees(pdfium.FPDFText_GetCharAngle(textpage, index)) % 360 / 90, 2) % 4
        # Turn everything so that the text runs to the right.
        if turn == 0:
            yield text, box.left, box.right, y.value, box.top - box.bottom, 0
        elif turn == 1:
            yield text, -box.top, -box.bottom, x.value, box.right - box.left, 1
        elif turn == 2:
            yield text, -box.right, -box.left, -y.value, box.top - box.bottom, 2
        elif turn == 3:
            yield text, box.bottom, box.top, -x.value, box.right - box.left, 3


def _pieces(textpage: Any) -> Dict[int, List[_Piece]]:
    """Return the words of a page by the direction they are written in."""
    found: Dict[int, List[_Piece]] = {}
    last: Optional[_Piece] = None
    last_turn = -1.0
    for text, left, right, base, size, turn in _characters(textpage):
        if text.isspace() or size <= 0:
            last = None
            continue
        if (
            last is not None and turn == last_turn and abs(base - last.base) < 0.05 * size
            and abs(size - last.size) < 0.1 * size and -0.5 * size < left - last.right < 0.18 * size
        ):
            last.text += text
            last.right = max(last.right, right)
        else:
            last = _Piece(text, left, right, base, size)
            found.setdefault(int(turn), []).append(last)
            last_turn = turn
    return found


# ------------------------------------------------------------------ lines


def _raised_or_lowered(piece: _Piece, on: _Piece) -> bool:
    """Say if *piece* is an index or exponent of *on*, as in V_IN or 10²."""
    return (
        piece.size < 0.9 * on.size and -0.3 * on.size < piece.left - on.right < 0.3 * on.size
        and abs(piece.base - on.base) < 0.7 * on.size
    )


def _lines(pieces: Sequence[_Piece]) -> List[Line]:
    """Put pieces that stand on one line together, from top to bottom."""
    bases: List[float] = []  # of the line each piece belongs to
    for index, piece in enumerate(pieces):
        base = piece.base
        if index:
            before = pieces[index - 1]
            if _raised_or_lowered(piece, before) or (
                bases[-1] != before.base and abs(piece.base - before.base) < 0.05 * piece.size
                and abs(piece.size - before.size) < 0.1 * piece.size
                and abs(piece.left - before.right) < 0.4 * piece.size
            ):
                base = bases[-1]
        bases.append(base)

    lines: List[Tuple[float, Line]] = []
    for base, piece in sorted(zip(bases, pieces), key=lambda entry: -entry[0]):
        if lines and lines[-1][0] - base < 0.3 * piece.size:
            lines[-1][1].append(piece)
        else:
            lines.append((base, [piece]))
    return [_joined(sorted(line, key=lambda piece: piece.left)) for _, line in lines]


def _joined(line: Line) -> Line:
    """Join the words of a cell or sentence.  Wider gaps stay."""
    done: Line = []
    for piece in line:
        gap = piece.left - done[-1].right if done else 0
        size = max(piece.size, done[-1].size) if done else 0
        if done and gap < 0.7 * size:
            last = done[-1]
            last.text += (" " if gap > 0.13 * size else "") + piece.text
            last.right, last.size = max(last.right, piece.right), size
        else:
            done.append(_Piece(piece.text, piece.left, piece.right, piece.base, piece.size))
    return done


# ---------------------------------------------------------------- columns


def _side_by_side(lines: List[Line]) -> List[List[Line]]:
    """Take running text in two columns apart, so that each is read to its end.

    The two halves of a table are not that: their cells are mostly empty.
    """
    if len(lines) < 10:
        return [lines]
    left = min(line[0].left for line in lines)
    right = max(line[-1].right for line in lines)
    best: Tuple[int, int, int, float] = (0, 0, 0, 0.0)
    for step in range(40, 61, 2):
        middle = left + (right - left) * step / 100
        start = 0
        for end in range(len(lines) + 1):
            crossed = end == len(lines) or any(piece.left < middle < piece.right for piece in lines[end])
            if not crossed:
                continue
            part = lines[start:end]
            if len(part) > best[0] and _is_text(part, left, middle) and _is_text(part, middle, right):
                best = (end - start, start, end, middle)
            start = end + 1
    length, start, end, middle = best
    if not length:
        return [lines]
    halves = [
        [part for line in lines[start:end] if (part := [piece for piece in line if (piece.left < middle) == first])]
        for first in (True, False)
    ]
    above = _side_by_side(lines[:start]) if start else []
    below = _side_by_side(lines[end:]) if end < len(lines) else []
    return [*above, *halves, *below]


def _is_text(lines: List[Line], left: float, right: float) -> bool:
    """Say if the space between *left* and *right* is filled with sentences."""
    widths = [
        max(piece.width for piece in inside) for line in lines
        if (inside := [piece for piece in line if left <= piece.left and piece.right <= right])
    ]
    return len(widths) >= 6 and sum(width > 0.6 * (right - left) for width in widths) >= 0.5 * len(widths)


def _blocks(lines: List[Line]) -> List[List[Line]]:
    """Split where a larger gap separates the lines.

    The rows of a table can be far apart, but must stay together: their columns
    only mean something below the heading.
    """
    blocks: List[List[Line]] = []
    for line in lines:
        near = 5.0 if blocks and len(line) > 1 and len(blocks[-1][-1]) > 1 else 2.2
        if blocks and blocks[-1][-1][0].base - line[0].base < near * max(piece.size for piece in line):
            blocks[-1].append(line)
        else:
            blocks.append([line])
    return blocks


def _written(block: List[Line]) -> List[str]:
    """Write a block with what is in one column on the page in one column of the text."""
    left = min(line[0].left for line in block)
    width = max(line[-1].right for line in block) - left
    # A sentence across the page is in no column.
    cells = [piece for line in block for piece in line if len(line) > 1 or piece.width < 0.5 * width]
    column: Dict[float, int] = {}
    at = 0
    ending = sorted(cells, key=lambda piece: piece.right)
    done = 0
    for start in sorted({piece.left for piece in cells}):
        while done < len(ending) and ending[done].right <= start:
            piece = ending[done]
            at = max(at, column[piece.left] + len(piece.text) + 2)
            done += 1
        column[start] = at
    written = []
    for line in block:
        text = ""
        for piece in line:
            place = column.get(piece.left, 0)
            if place > _WIDEST_LINE:  # a drawing, not a table
                place = len(text) + 3
            text = text.ljust(place) if len(text) < place or not text else text + "  "
            text += piece.text
        written.append(re.sub(r"(?:[.·] ?){5,}", " ... ", text).rstrip())
    return written


# ------------------------------------------------------------------ pages


def _read(directions: Dict[int, List[_Piece]]) -> Tuple[int, List[Line], List[List[Line]]]:
    """Return the direction most of the text runs in, its lines, and these in the order they are read, in blocks."""
    main = max(directions, key=lambda turn: sum(len(piece.text) for piece in directions[turn]))
    lines = _lines(directions[main])
    return main, lines, [block for part in _side_by_side(lines) for block in _blocks(part)]


def _page(page: Any) -> Dict[str, Any]:
    """Return the text of a page, and its larger lines as possible headings."""
    directions = _pieces(page.get_textpage())
    if not directions:
        return {"text": "", "note": _why_empty(page), "large": []}
    main, lines, blocks = _read(directions)
    del directions[main]
    text = "\n\n".join("\n".join(_written(block)) for block in blocks)
    if other := [" ".join(piece.text for piece in line) for pieces in directions.values() for line in _lines(pieces)]:
        text += "\n\nWritten sideways: " + "; ".join(other)
    text = _HIDDEN.sub("", text)

    letters = [character for character in text if not character.isspace()]
    unknown = letters.count("\ufffd")
    note = ""
    if len(letters) - unknown < _LITTLE_TEXT:
        note = _why_empty(page) or ""
    if unknown > 0.3 * len(letters):
        note = "unreadable"
    usual = median(piece.size for line in lines for piece in line for _ in piece.text)
    large = [
        [round(line[0].size / usual, 2), line[0].text] for line in lines
        if len(line) == 1 and line[0].size > 1.12 * usual and 3 < len(line[0].text) < 90
    ]
    return {"text": text, "note": note, "large": large}


def _places(page: Any) -> Dict[str, Any]:
    """Say where each line of the text of :func:`_page` is: left, top, width and height in millimetres.

    An empty line has no place, and neither has what is written sideways.
    """
    import pypdfium2.raw as pdfium

    width, height = page.get_size()
    fine = 100  # for the library, which counts whole pixels
    x, y = ctypes.c_int(), ctypes.c_int()

    def on_paper(across: float, up: float, turn: int) -> Tuple[float, float]:
        """Undo the turn of :func:`_characters`, and that of the page."""
        left, bottom = {0: (across, up), 1: (up, -across), 2: (-across, -up), 3: (-up, across)}[turn]
        pdfium.FPDF_PageToDevice(page, 0, 0, round(width * fine), round(height * fine), 0, left, bottom, x, y)
        return x.value / fine * _MM, y.value / fine * _MM

    places: List[Optional[List[float]]] = []
    if directions := _pieces(page.get_textpage()):
        turn, _, blocks = _read(directions)
        for block in blocks:
            if places:
                places.append(None)
            for line in block:
                size = max(piece.size for piece in line)
                corners = [
                    on_paper(across, up, turn) for across in (line[0].left, max(piece.right for piece in line))
                    for up in (line[0].base - 0.25 * size, line[0].base + 0.8 * size)
                ]
                (left, right), (top, bottom) = ((min(of), max(of)) for of in zip(*corners))
                places.append([round(value, 2) for value in (left, top, right - left, bottom - top)])
    return {"width": round(width * _MM, 2), "height": round(height * _MM, 2), "lines": places}


def _why_empty(page: Any) -> str:
    """Return ``"picture"`` or ``"drawing"`` for a page that shows something else than text."""
    import pypdfium2.raw as pdfium

    kinds = Counter(item.type for item in page.get_objects(max_depth=3))
    if kinds[pdfium.FPDF_PAGEOBJ_IMAGE]:
        return "picture"
    return "drawing" if kinds[pdfium.FPDF_PAGEOBJ_PATH] + kinds[pdfium.FPDF_PAGEOBJ_SHADING] > 10 else "empty"


def _contents(document: Any) -> List[Dict[str, Any]]:
    entries = []
    for bookmark in document.get_toc(max_depth=6):
        target = bookmark.get_dest()
        page = target.get_index() if target else None
        title = " ".join(re.sub(r"<[^>]*>", "", bookmark.get_title()).split())
        if title and page is not None:
            entries.append({"level": bookmark.level, "title": _HIDDEN.sub("", title), "page": page + 1})
    return entries


def read_text(source: str, out: TextIO) -> None:
    import pypdfium2

    document = pypdfium2.PdfDocument(source)

    def write(entry: Dict[str, Any]) -> None:
        out.write(json.dumps(entry, ensure_ascii=False) + "\n")
        out.flush()

    try:
        contents = _contents(document)
    except pypdfium2.PdfiumError:
        contents = []
    title = re.sub(r"<[^>]*>", "", document.get_metadata_dict().get("Title", ""))
    write({"title": " ".join(title.split()), "pages": len(document), "contents": contents})
    for index in range(len(document)):
        try:
            page = document[index]
            write(_page(page))
            page.close()
        except pypdfium2.PdfiumError:
            write({"text": "", "note": "broken", "large": []})


def png_of(page: Any, scale: float) -> bytes:
    """Draw a page of the library as a PNG, *scale* pixels for each point.

    Its rows are stored without a filter, so that :func:`.kicad.png.cut_png` has little to do.
    """
    picture = page.render(scale=scale, rev_byteorder=True, prefer_bgrx=False)
    data, stride, row = bytes(picture.buffer), picture.stride, picture.width * picture.n_channels
    kind = {1: 0, 3: 2, 4: 6}[picture.n_channels]
    raw = b"".join(b"\0" + data[y * stride:y * stride + row] for y in range(picture.height))

    def chunk(name: bytes, content: bytes) -> bytes:
        return struct.pack(">I", len(content)) + name + content + struct.pack(">I", zlib.crc32(name + content))

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", picture.width, picture.height, 8, kind, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")
    )


def draw(source: str, target: str, number: int, dpi: int, places: str = "") -> None:
    """Draw a page as a PNG, and write where its lines are to the file *places*."""
    import pypdfium2

    page = pypdfium2.PdfDocument(source)[number - 1]
    with open(target, "wb") as file:
        file.write(png_of(page, min(dpi / 72, 3000 / max(page.get_size()))))
    if places:
        with open(places, "w", encoding="utf-8") as file:
            json.dump(_places(page), file)


def main(arguments: Sequence[str]) -> int:
    """Run one job.  2 means that the file needs a password, 3 that it is no readable PDF."""
    import pypdfium2
    import pypdfium2.raw as pdfium

    job, source, target, *more = arguments
    try:
        if job == "picture":
            draw(source, target, int(more[0]), int(more[1]), *more[2:])
        else:
            with open(target, "w", encoding="utf-8") as out:
                read_text(source, out)
    except pypdfium2.PdfiumError as exc:
        locked = getattr(exc, "err_code", None) in (pdfium.FPDF_ERR_PASSWORD, pdfium.FPDF_ERR_SECURITY)
        return 2 if locked or "password" in str(exc).lower() else 3
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
