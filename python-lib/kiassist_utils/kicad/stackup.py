"""What a board is made of from front to back: how thick, of what, and which nets have copper areas."""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List

from ..kicad_parser.pcb import Path2D, PCBBoard, PCBMaterial, area_of

__all__ = ["stackup_of"]


def stackup_of(board: PCBBoard) -> Dict[str, Any]:
    """Return the layers of *board*, read with its fills, with their copper areas, and how far copper layers are apart."""
    whole = _board_area(board.outline)
    layers: List[Dict[str, Any]] = [_layer(material) for material in board.stackup] or [{"name": name} for name in board.layers]
    for layer in layers:
        if areas := _areas(board, layer["name"], whole):
            layer["areas"] = areas
    answer: Dict[str, Any] = {"thickness_mm": round(board.thickness, 3), "layers": layers}
    if any(not zone.filled and not zone.forbids for zone in board.zones):
        answer["not_filled"] = "Some copper areas are not filled, so they count with their outline. The user fills them in KiCad with B."
    if not board.stackup:
        answer["note"] = (
            "The board has no stackup, so how far the layers are apart is not known, and an impedance cannot be worked "
            "out. The board maker says what it uses; the user enters it in KiCad under Board Setup > Physical Stackup."
        )
        return answer
    between = answer["between_copper"] = _between(board.stackup)
    if len(between) > 1 and len({gap["mm"] for gap in between}) == 1:
        answer["note"] = (
            "All copper layers are equally far apart, as KiCad sets a new board. Few board makers build it like that: "
            "with them the outer layers are often 0.1 to 0.2 mm above the next. Ask for the real stackup before an "
            "impedance counts."
        )
    return answer


def _layer(material: PCBMaterial) -> Dict[str, Any]:
    entry: Dict[str, Any] = {"name": material.name, "type": material.type, "thickness_mm": round(material.thickness, 4)}
    if material.material:
        entry["material"] = material.material
    if material.epsilon_r:
        entry["epsilon_r"] = material.epsilon_r
    if material.loss_tangent:
        entry["loss_tangent"] = material.loss_tangent
    return entry


def _areas(board: PCBBoard, layer: str, whole: float) -> List[Dict[str, Any]]:
    """Return the nets with copper areas on *layer* and how much of the board they cover."""
    covered: Dict[str, float] = defaultdict(float)
    for zone in board.zones:
        if not zone.forbids and zone.on(layer):
            covered[zone.net] += zone.filled.get(layer, 0.0) if zone.filled else sum(map(area_of, zone.outline))
    return [
        {"net": net, **({"percent_of_board": min(100, round(100 * area / whole))} if whole else {"mm2": round(area)})}
        for net, area in sorted(covered.items(), key=lambda entry: -entry[1]) if area
    ]


def _between(stackup: List[PCBMaterial]) -> List[Dict[str, Any]]:
    """Return the distance from each copper layer to the next, with the epsilon_r of what is there."""
    found, last, inside = [], "", []
    for material in stackup:
        if not material.is_copper:
            inside.append(material)
            continue
        if last:
            entry: Dict[str, Any] = {"from": last, "to": material.name, "mm": round(sum(m.thickness for m in inside), 4)}
            if inside and all(m.epsilon_r for m in inside):
                # Layers on top of each other act like capacitors in a row.
                entry["epsilon_r"] = round(sum(m.thickness for m in inside) / sum(m.thickness / m.epsilon_r for m in inside), 2)
            found.append(entry)
        last, inside = material.name, []
    return found


def _board_area(outline: List[Path2D]) -> float:
    """Return the area inside the lines of the outline, less the cutouts, without joining the lines."""
    lines = [line for path in outline for line in zip(path, path[1:])]
    if not lines:
        return 0.0
    top, bottom = min(y for line in lines for _, y in line), max(y for line in lines for _, y in line)
    step, area = (bottom - top) / 400, 0.0
    for number in range(400):
        y = top + (number + 0.5) * step
        crossed = sorted(x1 + (y - y1) * (x2 - x1) / (y2 - y1) for (x1, y1), (x2, y2) in lines if (y1 > y) != (y2 > y))
        area += step * sum(end - start for start, end in zip(crossed[::2], crossed[1::2]))
    return area
