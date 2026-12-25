"""Draws the symbol of a part that has none anywhere, from the pin table of its datasheet.

A model reads the table, and everything that is shown follows from it here:
supplies are on top, grounds at the bottom, inputs on the left and outputs on
the right, all on KiCad's grid.  The user looks at the drawing on the page
"Parts" before anything is saved.
"""

from __future__ import annotations

import math
import re
import threading
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence

from ..kicad.session import KiCadError
from ..kicad_parser.sexpr import QStr, SExpr, serialize
from .loaded_part import LoadedPart
from .pin_pads import _expand as expand_stacked_pins

TYPES = (
    "input", "output", "bidirectional", "tri_state", "passive", "free", "unspecified", "power_in", "power_out",
    "open_collector", "open_emitter", "no_connect",
)
SIDES = ("left", "right", "top", "bottom")

_GRID = 2.54
_TEXT = 1.27
#: The width of a letter, with the space after it.
_LETTER = 1.15
_GROUND = re.compile(r"^(?:[A-Z]?GND[A-Z]?\d*|VSS\w*|VEE|V[-−]|0V|EP|E?PAD|THERMAL.*|EXPOSED.*)$", re.IGNORECASE)
#: Drawings that are kept for the user to open.
_KEPT = 30


@dataclass(frozen=True)
class DrawnPin:
    number: str
    name: str
    type: str = "unspecified"
    side: str = ""


def read_pins(rows: Sequence[Mapping[str, Any]]) -> List[DrawnPin]:
    """Return the pins that a model gave, one for each number.

    Raises:
        KiCadError: Something is missing, unknown or there twice.
    """
    if isinstance(rows, (str, Mapping)) or not rows:
        raise KiCadError('Give the pins as a list such as [{"number": "1", "name": "VIN", "type": "power_in"}].')
    pins: Dict[str, DrawnPin] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            raise KiCadError(f"Each pin needs number, name and type, not {row!r}.")
        numbers, name = str(row.get("number") or "").strip(), " ".join(str(row.get("name") or "").split())
        kind, side = str(row.get("type") or "unspecified").strip().lower(), str(row.get("side") or "").strip().lower()
        if not numbers or not name:
            raise KiCadError(f"Each pin needs number and name, not {dict(row)!r}.")
        if kind not in TYPES:
            raise KiCadError(f"Pin {numbers} cannot be “{kind}”. A pin is one of {', '.join(TYPES)}.")
        if side and side not in SIDES:
            raise KiCadError(f"The side of pin {numbers} is one of {', '.join(SIDES)}, not “{side}”.")
        for number in expand_stacked_pins(f"[{re.sub(r'\s*[-–]\s*', '-', numbers)}]"):
            if number in pins:
                raise KiCadError(f"Pin {number} is there twice. Use the column of one package.")
            pins[number] = DrawnPin(number, name, kind, side)
    return list(pins.values())


def _sides(pins: Sequence[DrawnPin]) -> Dict[str, List[DrawnPin]]:
    """Say on which side each pin goes.  Those that can be anywhere fill up the left side, then the right one."""
    sides: Dict[str, List[DrawnPin]] = {side: [] for side in SIDES}
    anywhere: List[DrawnPin] = []
    for pin in pins:
        if pin.side:
            sides[pin.side].append(pin)
        elif _GROUND.match(pin.name):
            sides["bottom"].append(pin)
        elif pin.type == "power_in":
            sides["top"].append(pin)
        elif pin.type == "input":
            sides["left"].append(pin)
        elif pin.type in ("output", "power_out", "open_collector", "open_emitter"):
            sides["right"].append(pin)
        else:
            anywhere.append(pin)
    count = len(sides["left"]) + len(sides["right"]) + len(anywhere)
    more_left = max(0, math.ceil(count / 2) - len(sides["left"]))
    sides["left"] += anywhere[:more_left]
    sides["right"] += anywhere[more_left:]
    return sides


def _length(pins: Sequence[DrawnPin]) -> float:
    """Return how much room the longest name takes.  ``~{RESET}`` is drawn as RESET with a bar."""
    return max((len(re.sub(r"~\{(.*?)\}", r"\1", pin.name)) for pin in pins), default=0) * _LETTER


def _half(size: float) -> float:
    """Return half of a size that is at least *size*, so that both edges are on the grid."""
    return math.ceil(size / 2 / _GRID - 1e-9) * _GRID


def draw_symbol(name: str, pins: Sequence[DrawnPin], prefix: str = "U") -> str:
    """Return the text of a symbol with *pins* around a box."""
    sides = _sides(pins)
    rows, columns = (max(len(sides[a]), len(sides[b])) for a, b in (("left", "right"), ("top", "bottom")))
    # The names inside must not run into each other: those of the sides, and between them the upright ones.
    half_width = _half(max(_length(sides["left"]) + _length(sides["right"]) + (columns + 1) * _GRID, 4 * _GRID))
    half_height = _half(max((rows + 1) * _GRID, _length(sides["top"]) + _length(sides["bottom"]) + _GRID, 2 * _GRID))
    reach = _GRID if all(len(pin.number) < 3 for pin in pins) else 2 * _GRID

    def effects(*more: SExpr) -> List[SExpr]:
        return ["effects", ["font", ["size", _TEXT, _TEXT]], *more]

    def at(x: float, y: float, angle: int = 0) -> List[SExpr]:
        return ["at", round(x, 4) + 0.0, round(y, 4) + 0.0, angle]

    def drawn(pin: DrawnPin, x: float, y: float, angle: int) -> List[SExpr]:
        return [
            "pin", pin.type, "line", at(x, y, angle), ["length", reach], ["name", QStr(pin.name), effects()],
            ["number", QStr(pin.number), effects()],
        ]

    def property(key: str, value: str, x: float, y: float, *more: SExpr) -> List[SExpr]:  # noqa: A001
        return ["property", QStr(key), QStr(value), at(x, y), effects(*more)]

    first_row = half_height - _GRID * (1 + max(0, round(2 * half_height / _GRID) - 1 - rows) // 2)
    placed = [drawn(pin, -half_width - reach, first_row - row * _GRID, 0) for row, pin in enumerate(sides["left"])]
    placed += [drawn(pin, half_width + reach, first_row - row * _GRID, 180) for row, pin in enumerate(sides["right"])]
    for side, y, angle in (("top", half_height + reach, 270), ("bottom", -half_height - reach, 90)):
        start = -((len(sides[side]) - 1) // 2) * _GRID
        placed += [drawn(pin, start + column * _GRID, y, angle) for column, pin in enumerate(sides[side])]

    after_top = (len(sides["top"]) // 2) * _GRID + _TEXT if sides["top"] else 0.0
    safe = re.sub(r"[^\w.+-]", "_", name) or "part"
    return serialize([
        "symbol", QStr(safe), ["exclude_from_sim", "no"], ["in_bom", "yes"], ["on_board", "yes"],
        property("Reference", prefix, -half_width, half_height + _TEXT, ["justify", "left"]),
        property("Value", name, after_top, half_height + _TEXT, ["justify", "left"]),
        ["symbol", QStr(f"{safe}_0_1"), [
            "rectangle", ["start", -half_width, half_height], ["end", half_width, -half_height],
            ["stroke", ["width", 0.254], ["type", "default"]], ["fill", ["type", "background"]],
        ]],
        ["symbol", QStr(f"{safe}_1_1"), *placed],
    ], number_precision=4)


# ------------------------------------------------------------ for the user


class DrawnParts:
    """What was drawn since the start, by the name of the part, for the user to open."""

    def __init__(self) -> None:
        self._parts: "OrderedDict[str, LoadedPart]" = OrderedDict()
        self._lock = threading.Lock()

    def keep(self, part: LoadedPart) -> None:
        with self._lock:
            self._parts.pop(part.name.lower(), None)
            self._parts[part.name.lower()] = part
            while len(self._parts) > _KEPT:
                self._parts.popitem(last=False)

    def get(self, name: str) -> Optional[LoadedPart]:
        with self._lock:
            return self._parts.get(name.strip().lower())


drawn_parts = DrawnParts()
