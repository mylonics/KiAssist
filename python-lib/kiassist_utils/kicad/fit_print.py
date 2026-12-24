"""A drawing of the board in its real size, to lay into the enclosure before the board is ordered."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

from .cli import MIN_API_VERSION, find_kicad_cli, run_kicad_cli
from .design import find_design, read_current, write_copy
from .geometry import MM, Box, item_box
from .session import KiCadError, windowless

__all__ = ["fit_print"]

FOLDER = "print"
_BAR_MM = 50
_BAR_GAP_MM = 6
_SHEETS_MM = {
    "A5": (210, 148), "A4": (297, 210), "A3": (420, 297), "A2": (594, 420), "A1": (841, 594), "A0": (1189, 841),
    "A": (279.4, 215.9), "B": (431.8, 279.4), "C": (558.8, 431.8), "D": (863.6, 558.8), "E": (1117.6, 863.6),
    "USLetter": (279.4, 215.9), "USLegal": (355.6, 215.9), "USLedger": (431.8, 279.4),
}


def _sheet(content: str) -> Tuple[str, float, float]:
    """Return the name and size of the drawing sheet of a board file."""
    found = re.search(r'\(paper "?([\w]+)"?(?: ([\d.]+) ([\d.]+))?( portrait)?', content[:5000])
    name, width, height, portrait = found.groups() if found else ("A4", None, None, None)
    size = (float(width), float(height)) if width else _SHEETS_MM.get(name, _SHEETS_MM["A4"])
    return name, *(reversed(size) if portrait else size)


def _draw_scale(board: Any, edge: Box, mirrored: bool) -> Box:
    """Draw a bar of known length below the board, and return its area."""
    from kipy.board_types import BoardSegment, BoardText
    from kipy.geometry import Vector2
    from kipy.proto.board.board_types_pb2 import BoardLayer
    from kipy.proto.common.types import HorizontalAlignment, VerticalAlignment

    left, y = (edge.left + edge.right) // 2 - _BAR_MM * MM // 2, edge.bottom + _BAR_GAP_MM * MM
    right, items = left + _BAR_MM * MM, []
    for start, end in (((left, y), (right, y)), *(((x, y - MM), (x, y + MM)) for x in (left, right))):
        line = BoardSegment()
        line.start, line.end = Vector2.from_xy(*start), Vector2.from_xy(*end)
        line.layer, line.attributes.stroke.width = BoardLayer.BL_Dwgs_User, MM // 10
        items.append(line)
    text = BoardText()
    text.value, text.layer = f"This line must be {_BAR_MM} mm long. Print at 100 %.", BoardLayer.BL_Dwgs_User
    text.position = Vector2.from_xy((left + right) // 2, y + 3 * MM)
    text.attributes.size = Vector2.from_xy(3 * MM // 2, 3 * MM // 2)
    text.attributes.stroke_width, text.attributes.mirrored = MM // 5, mirrored
    text.attributes.horizontal_alignment = HorizontalAlignment.HA_CENTER
    text.attributes.vertical_alignment = VerticalAlignment.VA_CENTER
    board.create_items([*items, text])
    return Box(left, y - MM, right, y + 5 * MM)


def fit_print(path: str) -> Dict[str, Any]:
    """Make the PDF files, one for each side with parts, in the folder of the project.

    The back is drawn as one looks at it when the board is turned over.
    """
    from kipy.proto.board.board_types_pb2 import BoardLayer

    design = find_design(path)
    if not design.is_board:
        design = design.partner()
    cli = find_kicad_cli(MIN_API_VERSION)
    if cli is None:
        raise KiCadError("KiAssist needs KiCad 11 or newer for this, and it was not found.")
    files = read_current(design)
    name, width, height = _sheet(files[design.root.name].decode("utf-8", "replace"))
    made: Dict[Path, bytes] = {}
    with tempfile.TemporaryDirectory(prefix="kiassist-print-", ignore_cleanup_errors=True) as folder:
        for side, prefix in (("front", "F"), ("back", "B")):
            work = Path(folder).resolve() / side
            work.mkdir()
            root = write_copy(design, files, work)
            with windowless(root) as kicad:
                board = kicad.get_board()
                edges = [box for shape in board.get_shapes() if shape.layer == BoardLayer.BL_Edge_Cuts and (box := item_box(shape))]
                if not edges:
                    raise KiCadError("The board has no outline yet, so there is nothing to try in the enclosure.")
                parts = {footprint.layer for footprint in board.get_footprints()}
                if side == "back" and BoardLayer.BL_B_Cu not in parts:
                    break
                edge = edges[0]
                for box in edges[1:]:
                    edge = edge.joined(box)
                whole = edge.joined(_draw_scale(board, edge, side == "back"))
                if not Box(0, 0, round(width * MM), round(height * MM)).contains(whole):
                    raise KiCadError(
                        f"The board and the line to measure do not fit on the {name} drawing sheet of the board. Move the "
                        "board into the sheet, or choose a larger sheet in File > Page Settings, then try again."
                    )
                board.save()
            pdf = work / "out.pdf"
            code, out, err = run_kicad_cli(cli.path, [
                "pcb", "export", "pdf", "--mode-single", "--scale", "1", "--black-and-white", "--drill-shape-opt", "2",
                "--no-property-popups", "--layers", f"Edge.Cuts,Dwgs.User,{prefix}.Fab,{prefix}.Courtyard,{prefix}.SilkS",
                *(["--mirror"] if side == "back" else []), "--output", str(pdf), str(root),
            ], timeout=60)
            if code or not pdf.is_file():
                raise KiCadError(f"KiCad could not make the drawing: {(err or out).strip()[-300:] or f'exit code {code}'}")
            made[design.folder / FOLDER / f"{design.root.stem}_real-size_{side}.pdf"] = pdf.read_bytes()
    try:
        for target, content in made.items():
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(content)
    except OSError as exc:
        raise KiCadError(f"The drawing could not be written: {exc}") from exc
    size = f"{(edge.right - edge.left) / MM:.1f} x {(edge.bottom - edge.top) / MM:.1f} mm"
    steps: List[str] = [
        f"Print on {name} paper at 100 % (not 'fit to page'), and measure the line below the board: it must be {_BAR_MM} mm long.",
        "Glue it to card, cut it out along the outline, and lay it into the enclosure.",
        "Check the screws, the openings for connectors, and that nothing sits below the edge of the lid.",
    ]
    return {"files": [str(target) for target in made], "board": size, "sheet": name, "steps": steps}
