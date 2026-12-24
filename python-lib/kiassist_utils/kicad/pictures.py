"""Pictures of a design with the changes of an edit marked."""

from __future__ import annotations

import base64
import logging
import struct
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

from .changeset import ChangeSet, Item
from .cli import MIN_API_VERSION, find_kicad_cli, run_kicad_cli
from .geometry import GRID, MM, Box, item_box

logger = logging.getLogger(__name__)

_SHEET_DPI = 200
_BOARD_DPI = 400
_MAX_PICTURES = 3
#: With more changes than this, only added and removed items are marked.
_MAX_MARKS = 40


@dataclass(frozen=True)
class Picture:
    """One sheet or board.  Lengths are millimetres from the page corner."""

    title: str
    png: bytes
    width: float
    height: float
    #: The part of the page worth showing: left, top, width, height.
    view: Tuple[float, float, float, float]
    #: ``("added" | "changed" | "removed", left, top, width, height)``
    marks: Tuple[Tuple[str, float, float, float, float], ...]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "image": "data:image/png;base64," + base64.b64encode(self.png).decode("ascii"),
            "width": self.width, "height": self.height, "view": list(self.view),
            "marks": [
                {"kind": kind, "x": x, "y": y, "width": w, "height": h} for kind, x, y, w, h in self.marks
            ],
        }


def _png_size(png: bytes) -> Tuple[int, int]:
    if png[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    return struct.unpack(">II", png[16:24])


def _export(arguments: Sequence[str], source: Path) -> bytes:
    cli = find_kicad_cli(MIN_API_VERSION)
    if cli is None:
        raise OSError("kicad-cli was not found")
    with tempfile.TemporaryDirectory(prefix="kiassist-png-") as folder:
        code, out, err = run_kicad_cli(cli.path, [*arguments, "--output", folder, str(source)], timeout=60)
        made = sorted(Path(folder).glob("*.png"))
        if not made:
            raise OSError(f"kicad-cli made no picture ({code}): {(err or out).strip()[-300:]}")
        return made[0].read_bytes()


def _marks(sheet: str, changes: ChangeSet) -> List[Tuple[str, Box]]:
    groups: List[Tuple[str, Sequence[Item]]] = [
        ("removed", changes.removed), ("added", changes.created),
        ("changed", [after for _, after in changes.updated]),
    ]
    return [
        (kind, box.grown(GRID // 2)) for kind, items in groups for item in items
        if item.sheet == sheet and (box := item_box(item.wrapper)) is not None
    ]


def _picture(title: str, png: bytes, dpi: int, marks: List[Tuple[str, Box]], margin: int, smallest: Tuple[int, int]) -> Picture:
    width, height = (pixels / dpi * 25.4 for pixels in _png_size(png))
    page = Box(0, 0, int(width * MM), int(height * MM))
    view = page
    if marks:
        area = marks[0][1]
        for _, box in marks[1:]:
            area = area.joined(box)
        extra_x = max(smallest[0] - (area.right - area.left) - 2 * margin, 0) // 2
        extra_y = max(smallest[1] - (area.bottom - area.top) - 2 * margin, 0) // 2
        view = Box(
            max(area.left - margin - extra_x, 0), max(area.top - margin - extra_y, 0),
            min(area.right + margin + extra_x, page.right), min(area.bottom + margin + extra_y, page.bottom),
        )
        if view.left >= view.right or view.top >= view.bottom:
            view = page  # drawn beside the page

    if len(marks) > _MAX_MARKS:
        marks = [mark for mark in marks if mark[0] != "changed"]

    def shape(box: Box) -> Tuple[float, float, float, float]:
        return tuple(round(v / MM, 2) for v in (box.left, box.top, box.right - box.left, box.bottom - box.top))

    return Picture(
        title, png, round(width, 2), round(height, 2), shape(view),
        tuple((kind, *shape(box)) for kind, box in marks),
    )


def sheet_pictures(root: Path, sheets: Dict[str, Any], changes: ChangeSet) -> List[Picture]:
    """Draw the sheets that *changes* touches.

    Args:
        root:   Saved schematic that has the changes in it.
        sheets: Every sheet by its key, with its ``name`` and ``page``.
    """
    counts = Counter(item.sheet for item in (*changes.created, *changes.removed, *(a for _, a in changes.updated)))
    pictures = []
    for key, _ in counts.most_common(_MAX_PICTURES):
        sheet = sheets[key]
        png = _export(["sch", "export", "png", "--dpi", str(_SHEET_DPI), "--pages", sheet.page], root)
        pictures.append(_picture(sheet.name, png, _SHEET_DPI, _marks(key, changes), 15 * MM, (110 * MM, 70 * MM)))
    return pictures


def board_picture(board: Path, changes: ChangeSet) -> Picture:
    """Draw a board seen from the side with most of the changes."""
    from kipy.proto.board.board_types_pb2 import BoardLayer
    from kipy.util.board_layer import canonical_name

    items = [*changes.created, *changes.removed, *(after for _, after in changes.updated)]
    layers = Counter(layer for item in items if (layer := getattr(item.wrapper, "layer", None)) is not None)
    front, back = layers[BoardLayer.BL_F_Cu], layers[BoardLayer.BL_B_Cu]
    near, far = ("B", "F") if back > front else ("F", "B")
    inner = [name for layer in layers if (name := canonical_name(layer)).startswith("In") and name.endswith(".Cu")]
    png = _export([
        "pcb", "export", "png", "--dpi", str(_BOARD_DPI), "--use-theme-background",
        "--layers", f"{far}.Cu", "--common-layers", ",".join([f"{near}.Cu", *inner, f"{near}.Silkscreen", "Edge.Cuts"]),
    ], board)
    title = "Board, back" if near == "B" else "Board, front"
    return _picture(title, png, _BOARD_DPI, _marks("", changes), 5 * MM, (40 * MM, 25 * MM))


def reference_of(item: Any) -> str:
    """Return the reference of a part on a sheet or board, ``""`` for other items."""
    if type(item).__name__ == "FootprintInstance":
        return item.reference_field.text.value
    return getattr(item, "reference", "")
