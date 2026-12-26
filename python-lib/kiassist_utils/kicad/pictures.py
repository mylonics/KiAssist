"""Pictures of a design with the changes of an edit marked."""

from __future__ import annotations

import logging
import os
import tempfile
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from ..cancellation import cancel_scope, current_event
from .changeset import ChangeSet, Item, is_schematic
from .cli import MIN_API_VERSION, find_kicad_cli, run_kicad_cli
from .design import find_design, read_current, write_copy
from .geometry import GRID, MM, Box, item_box
from .png import cut_png, data_url, png_size
from .session import KiCadError, windowless

logger = logging.getLogger(__name__)

_SHEET_DPI = 200
_BOARD_DPI = 400
#: Pixels.  Models make larger pictures smaller, and texts get hard to read.
_LONGEST_SIDE = 1_560
_MAX_PICTURES = 3
#: With more changes than this, only added and removed items are marked.
_MAX_MARKS = 40

#: How changes are framed for a model.
_COLORS = {"added": (22, 163, 74), "changed": (37, 99, 235), "removed": (220, 38, 38)}

#: The library that draws PDFs does one thing at a time.
_pdfium = threading.Lock()

_FRONT, _BACK, _NEW_PARTS = "Board, front", "Board, back", "New parts"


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
            "title": self.title, "board": self.title in (_FRONT, _BACK, _NEW_PARTS),
            "image": data_url(self.png),
            "width": self.width, "height": self.height, "view": list(self.view),
            "marks": [
                {"kind": kind, "x": x, "y": y, "width": w, "height": h} for kind, x, y, w, h in self.marks
            ],
        }

    def for_model(self) -> bytes:
        """Return the part worth showing as a PNG, with the marks drawn in.

        Added is framed in green, changed in blue and removed in red.
        """
        scale = png_size(self.png)[0] / self.width

        def pixels(x: float, y: float, width: float, height: float) -> Tuple[int, int, int, int]:
            return round(x * scale), round(y * scale), round((x + width) * scale), round((y + height) * scale)

        return cut_png(self.png, pixels(*self.view), [(pixels(*box), _COLORS[kind]) for kind, *box in self.marks])


def _export(arguments: Sequence[str], source: Path, kind: str = "png") -> bytes:
    cli = find_kicad_cli(MIN_API_VERSION)
    if cli is None:
        raise OSError("kicad-cli was not found")
    with tempfile.TemporaryDirectory(prefix="kiassist-png-") as folder:
        # PNGs get a folder and choose their names themselves.
        target = folder if kind == "png" else str(Path(folder, f"page.{kind}"))
        code, out, err = run_kicad_cli(cli.path, [*arguments, "--output", target, str(source)], timeout=60)
        made = sorted(Path(folder).glob(f"*.{kind}"))
        if not made:
            raise OSError(f"kicad-cli made no picture ({code}): {(err or out).strip()[-300:]}")
        return made[0].read_bytes()


def sheet_png(root: Path, page: str, dpi: int) -> bytes:
    """Draw the sheet with the number *page* of a saved schematic.

    Through a PDF, which looks the same: KiCad takes several times as long for
    a PNG, and stores it so that cutting a part out of it takes long as well.
    """
    import pypdfium2

    from ..pdf_text import png_of

    pdf = _export(["sch", "export", "pdf", "--pages", page], root, "pdf")
    with _pdfium:
        try:
            document = pypdfium2.PdfDocument(pdf)
            try:
                return png_of(document[0], dpi / 72)
            finally:
                document.close()
        except pypdfium2.PdfiumError as exc:
            raise OSError(f"The drawing of the sheet could not be read: {exc}") from exc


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
    width, height = (pixels / dpi * 25.4 for pixels in png_size(png))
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


def sheet_pictures(
    root: Path, sheets: Dict[str, Any], changes: ChangeSet, titles: Mapping[str, Box] = MappingProxyType({}),
) -> List[Picture]:
    """Draw the sheets that *changes* touches.

    Args:
        root:   Saved schematic that has the changes in it.
        sheets: Every sheet by its key, with its ``name`` and ``page``.  Others are left out.
        titles: Where title blocks change, by the key of their sheet.
    """
    counts = Counter([*(item.sheet for item in (*changes.created, *changes.removed, *(a for _, a in changes.updated))), *titles])

    def draw(key: str) -> Picture:
        png = sheet_png(root, sheets[key].page, _SHEET_DPI)
        marks = _marks(key, changes) + ([("changed", titles[key])] if key in titles else [])
        return _picture(sheets[key].name, png, _SHEET_DPI, marks, 15 * MM, (110 * MM, 70 * MM))

    drawn = [key for key, _ in Counter({key: count for key, count in counts.items() if key in sheets}).most_common(_MAX_PICTURES)]
    if len(drawn) < 2:
        return [draw(key) for key in drawn]
    stop = current_event()

    def draw_beside(key: str) -> Picture:
        with cancel_scope(stop):
            return draw(key)

    with ThreadPoolExecutor(len(drawn)) as pool:
        return list(pool.map(draw_beside, drawn))


def board_pictures(board: Path, changes: ChangeSet, apart: Sequence[Item] = ()) -> List[Picture]:
    """Draw what *changes* touches on a board.

    Args:
        apart: New items that are not where they will stay.  They get a picture of their own.
    """
    if not apart:
        return [_board_picture(board, changes)] if changes else []
    away = {item.id for item in apart}
    pictures = [replace(_board_picture(board, ChangeSet(tuple(apart))), title=_NEW_PARTS)]
    rest = ChangeSet(tuple(item for item in changes.created if item.id not in away), changes.removed, changes.updated)
    return [*pictures, _board_picture(board, rest)] if rest else pictures


def _board_picture(board: Path, changes: ChangeSet) -> Picture:
    """Draw a board seen from the side with most of the changes."""
    from kipy.proto.board.board_types_pb2 import BoardLayer
    from kipy.util.board_layer import canonical_name

    items = [*changes.created, *changes.removed, *(after for _, after in changes.updated)]
    layers = Counter(layer for item in items if (layer := getattr(item.wrapper, "layer", None)) is not None)
    front, back = (layers[copper] + layers[printed] for copper, printed in (
        (BoardLayer.BL_F_Cu, BoardLayer.BL_F_SilkS), (BoardLayer.BL_B_Cu, BoardLayer.BL_B_SilkS),
    ))
    inner = [name for layer in layers if (name := canonical_name(layer)).startswith("In") and name.endswith(".Cu")]
    title, png = _board_png(board, back > front, _BOARD_DPI, inner)
    return _picture(title, png, _BOARD_DPI, _marks("", changes), 5 * MM, (40 * MM, 25 * MM))


def _board_png(board: Path, from_back: bool, dpi: int, inner: Sequence[str] = ()) -> Tuple[str, bytes]:
    near, far = ("B", "F") if from_back else ("F", "B")
    png = _export([
        "pcb", "export", "png", "--dpi", str(dpi), "--use-theme-background",
        "--layers", f"{far}.Cu", "--common-layers", ",".join([f"{near}.Cu", *inner, f"{near}.Silkscreen", "Edge.Cuts"]),
    ], board)
    return _BACK if from_back else _FRONT, png


def design_picture(
    path: str | os.PathLike, references: Sequence[str] = (), sheet: str = "", side: str = "",
) -> Tuple[str, bytes]:
    """Draw a design as it is now, for a model to look at.

    Args:
        path:       Project, schematic, sheet or board.
        references: Draw only what is around these parts.
        sheet:      The sheet to draw, for example ``/Power/``.
        side:       ``"front"`` or ``"back"`` of a board.

    Returns:
        What it shows, and a PNG.
    """
    design = find_design(path)
    with tempfile.TemporaryDirectory(prefix="kiassist-look-", ignore_cleanup_errors=True) as folder:
        root = write_copy(design, read_current(design), Path(folder).resolve())
        with windowless(root) as kicad:
            document = kicad.get_board() if design.is_board else kicad.get_schematic()
            title, page, items = _what_to_draw(document, design.sheet_file, set(references), sheet)
        if not items:
            missing = ", ".join(references) or sheet or design.root.name
            raise KiCadError(f"There is nothing to draw: {missing} was not found, or it is empty.")
        area: Optional[Box] = None
        for item in items:
            if box := item_box(item):
                area = box.joined(area)
        area = (area or Box(0, 0, 200 * MM, 150 * MM)).grown((5 if not references else 15 if design.is_board else 35) * MM)
        longest = max(area.right - max(area.left, 0), area.bottom - max(area.top, 0)) / MM / 25.4
        dpi = min(int(_LONGEST_SIDE / longest), _BOARD_DPI if design.is_board else _SHEET_DPI)
        if design.is_board:
            back = side == "back" or not side and bool(references) and all(_is_on_back(item) for item in items)
            title, png = _board_png(root, back, dpi)
        else:
            png = sheet_png(root, page, dpi)
    scale = dpi / 25.4 / MM
    return title, cut_png(png, tuple(round(value * scale) for value in (area.left, area.top, area.right, area.bottom)))


def _is_on_back(item: Any) -> bool:
    from kipy.proto.board.board_types_pb2 import BoardLayer

    return getattr(item, "layer", None) == BoardLayer.BL_B_Cu


def _what_to_draw(document: Any, sheet_file: str, references: Set[str], sheet: str) -> Tuple[str, str, List[Any]]:
    """Return the name and page of a sheet, and the items on it that count."""
    def chosen(items: Iterable[Any]) -> List[Any]:
        return [item for item in items if not references or reference_of(item) in references]

    if not is_schematic(document):
        return "", "", chosen(document.get_items())
    for candidate in document.iter_sheets():
        name = candidate.path.path_human_readable or "/"
        if sheet and name.strip("/").lower() != sheet.strip("/").lower():
            continue
        if sheet_file and not (sheet or references) and candidate.filename.replace("\\", "/") != sheet_file:
            continue
        if items := chosen(document.for_sheet(candidate).get_items()):
            return name, candidate.page_number, items
    return "", "", []


def reference_of(item: Any) -> str:
    """Return the reference of a part on a sheet or board, ``""`` for other items."""
    if type(item).__name__ == "FootprintInstance":
        return item.reference_field.text.value
    return getattr(item, "reference", "")
