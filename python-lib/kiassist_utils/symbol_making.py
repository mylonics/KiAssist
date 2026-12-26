"""Draws and changes symbols of a library, many pins in one call.

A model says what each pin is, and never where it goes: a new symbol is laid out
by :mod:`~kiassist_utils.importer.drawn_symbol`, and a pin that is added goes to
the next free place on its side of the body.  Nothing is written here.
"""

from __future__ import annotations

import math
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .importer.drawn_symbol import SIDES, TYPES, DrawnPin, _sides as sides_of, draw_symbol, read_pins
from .importer.pin_pads import _expand as expand, check_pins_and_pads
from .kicad.circuit import reference_key
from .kicad.session import KiCadError
from .kicad_parser._helpers import _find as find, _find_all as find_all
from .kicad_parser.library import LibraryDiscovery
from .kicad_parser.models import Position
from .kicad_parser.sexpr import SExpr, parse, serialize
from .kicad_parser.symbol_lib import Pin, SymbolDef, SymbolLibrary, SymbolUnit

__all__ = ["change_symbol", "create_symbol", "every_symbol"]

_GRID = 2.54
STYLES = (
    "line", "inverted", "clock", "inverted_clock", "input_low", "clock_low", "output_low", "edge_clock_high", "non_logic",
)
_CHANGES = ("name", "type", "style", "new_number", "x", "y", "angle", "length")
_ADDS = ("number", "name", "type", "side", "style", "x", "y", "angle", "length", "unit")
#: Where a pin on each side points.
_ANGLES = {"left": 0.0, "right": 180.0, "top": 270.0, "bottom": 90.0}


def _numbers(text: Any) -> List[str]:
    """Return ``4 7 8 9`` for ``"4, 7-9"``."""
    return expand(f"[{re.sub(r'\s*[-–]\s*', '-', str(text).strip())}]")


def _rows(rows: Any, what: str, example: str, allowed: Sequence[str]) -> List[Mapping[str, Any]]:
    if isinstance(rows, (str, Mapping)) or not all(isinstance(row, Mapping) for row in rows):
        raise KiCadError(f"{what} is a list such as [{example}].")
    for row in rows:
        if unknown := sorted(row.keys() - set(allowed)):
            raise KiCadError(f"{what} does not know {', '.join(unknown)}. It knows {', '.join(allowed)}.")
    return list(rows)


def _length(value: Any, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = math.nan
    if not math.isfinite(number):
        raise KiCadError(f"{name} must be a number, not {value!r}.")
    return number


def _one_of(value: Any, choices: Sequence[str], what: str) -> str:
    word = str(value).strip().lower()
    if word not in choices:
        raise KiCadError(f"{what} cannot be “{value}”. It is one of {', '.join(choices)}.")
    return word


# --------------------------------------------------------------- new ones


def create_symbol(
    library: SymbolLibrary, name: str, pins: Sequence[Mapping[str, Any]], prefix: str = "U",
    properties: Optional[Mapping[str, str]] = None, replace: bool = False,
) -> Dict[str, Any]:
    """Draw the symbol *name* with *pins* around a body and put it into *library*.

    With *replace* it takes the place of one with this name, and keeps the properties of that one which are not given.
    """
    drawn = read_pins(pins)
    # The name is made safe while it is drawn.
    symbol = SymbolDef.from_tree(parse(draw_symbol(name, drawn, prefix)))
    old = library.find_by_name(symbol.name)
    if old is not None and not replace:
        raise KiCadError(
            f"The library has a symbol {symbol.name} already. Change it with symbol_lib_modify_symbol, or set replace to draw it anew."
        )
    given = {"Footprint": "", "Datasheet": "", "Description": ""}
    if old is not None:
        given.update({one.key: one.value for one in old.properties if not one.private and one.key != "Reference"})
        if prefix == "U":
            prefix = next((one.value for one in old.properties if one.key == "Reference"), prefix)
    for key, value in {**given, "Reference": prefix, **(properties or {})}.items():
        symbol.set_property(str(key), str(value))
    if old is not None:
        library.symbols[library.symbols.index(old)] = symbol
    else:
        library.add_symbol(symbol)
    return {
        "symbol": symbol.name, "replaced": old is not None, "pins": len(drawn),
        "sides": {side: [f"{pin.number} {pin.name}" for pin in some] for side, some in sides_of(drawn).items() if some},
    }


# ---------------------------------------------------------------- changes


def change_symbol(
    library: SymbolLibrary, name: str, pins: Sequence[Mapping[str, Any]] = (), add_pins: Sequence[Mapping[str, Any]] = (),
    remove_pins: Sequence[str] = (), properties: Optional[Mapping[str, str]] = None,
) -> Dict[str, Any]:
    """Change pins and properties of the symbol *name*.  Everything that is not named stays as it is drawn."""
    symbol = library.find_by_name(name)
    if symbol is None:
        names = ", ".join(one.name for one in library.symbols[:30])
        raise KiCadError(f"There is no symbol {name!r} in the library. It has {names or 'no symbols'}.")
    changes = _rows(pins, "pins", '{"number": "4", "type": "output"}', ("number", *_CHANGES))
    more = _rows(add_pins, "add_pins", '{"number": "9", "name": "INT", "type": "output", "side": "right"}', _ADDS)
    if isinstance(remove_pins, str):
        remove_pins = [remove_pins]
    if not (changes or more or remove_pins or properties):
        raise KiCadError("Nothing to change was given.")
    if symbol.extends and (changes or more or remove_pins):
        raise KiCadError(f"{name} takes its pins from {symbol.extends}. Change that symbol, or draw {name} anew.")

    done: List[str] = []
    twice = {number for number, some in _by_number(symbol).items() if len(some) > 1}
    for text in remove_pins:
        for number in _numbers(text):
            for pin in _pins_named(symbol, number):
                _unit_of(symbol, pin).pins.remove(pin)
            done.append(f"{number} removed")
    # All are looked up first, so that two pins can take each other's number.
    found = [(row, [(number, _pins_named(symbol, number)) for number in _numbers(row.get("number") or "")]) for row in changes]
    for row, some in found:
        done += _changed(row, some)
    for row in more:
        done.append(_added(symbol, row))
    if again := sorted({n for n, some in _by_number(symbol).items() if len(some) > 1} - twice, key=reference_key):
        raise KiCadError(f"Two pins would have the number {', '.join(again)}.")
    for key, value in (properties or {}).items():
        before = next((one.value for one in symbol.properties if one.key == key and not one.private), None)
        symbol.set_property(str(key), str(value))
        done.append(f"{key}: {before!r} → {value!r}" if before else f"{key}: {value!r}")
    answer: Dict[str, Any] = {"symbol": name, "changed": done}
    if hidden := _on_one_place(symbol):
        answer["problems"] = [f"Pins {', '.join(some)} are on one place." for some in hidden]
    return answer


def every_symbol(library: SymbolLibrary, properties: Mapping[str, str]) -> Dict[str, Any]:
    """Set *properties* on every symbol of *library*."""
    if not properties:
        raise KiCadError("For all symbols at once only properties can be changed. Name a symbol to change its pins.")
    for symbol in library.symbols:
        for key, value in properties.items():
            symbol.set_property(str(key), str(value))
    return {"symbols": len(library.symbols), "changed": [f"{key}: {value!r}" for key, value in properties.items()]}


def _by_number(symbol: SymbolDef) -> Dict[str, List[Pin]]:
    """Return the pins by number, without those of the other way to draw the symbol."""
    found: Dict[str, List[Pin]] = {}
    for unit in symbol.units:
        for pin in unit.pins if unit.style < 2 else ():
            found.setdefault(pin.number, []).append(pin)
    return found


def _unit_of(symbol: SymbolDef, pin: Pin) -> SymbolUnit:
    return next(unit for unit in symbol.units if any(one is pin for one in unit.pins))


def _pins_named(symbol: SymbolDef, number: str) -> List[Pin]:
    found = [pin for pin in symbol.pins() if pin.number == number]
    if not found:
        raise KiCadError(f"{symbol.name} has no pin {number!r}. It has {symbol.pin_text()[:600] or 'no pins'}.")
    return found


def _changed(row: Mapping[str, Any], found: Sequence[Tuple[str, List[Pin]]]) -> List[str]:
    """Change the pins of one row, and say what changed."""
    given = {key: row[key] for key in _CHANGES if row.get(key) is not None}
    if not found or not given:
        raise KiCadError(f"Each pin needs its number and what to change, such as type, not {dict(row)!r}.")
    new = _numbers(given.pop("new_number")) if "new_number" in given else []
    if new and len(new) != len(found):
        raise KiCadError(f"new_number has {len(new)} numbers for {len(found)} pins.")
    if len(found) > 1 and ("x" in given and "y" in given):
        raise KiCadError("Several pins cannot go to one place. Give x or y, or a row for each pin.")
    done = []
    for place, (number, pins) in enumerate(found):
        said: List[str] = []
        for pin in pins:
            was = pin.name, pin.electrical_type, pin.graphic_style, tuple(pin.position), pin.length
            if "name" in given:
                pin.name = " ".join(str(given["name"]).split()) or "~"
            if "type" in given:
                pin.electrical_type = _one_of(given["type"], TYPES, f"Pin {number}")
            if "style" in given:
                pin.graphic_style = _one_of(given["style"], STYLES, f"The style of pin {number}")
            at = pin.position
            pin.position = Position(*(_length(given.get(key, now), key) for key, now in zip(("x", "y", "angle"), at)))
            pin.length = _length(given.get("length", pin.length), "length")
            now = pin.name, pin.electrical_type, pin.graphic_style, tuple(pin.position), pin.length
            said = said or [_text(old) + " → " + _text(one) for old, one in zip(was, now) if old != one]
            if new:
                pin.number = new[place]
        if new and new[place] != number:
            said.append(f"now {new[place]}")
        done.append(f"{number} {pins[0].name}: {', '.join(said) or 'as before'}")
    return done


def _text(value: Any) -> str:
    return " ".join(f"{part:g}" for part in value) if isinstance(value, tuple) else f"{value:g}" if isinstance(value, float) else str(value)


# --------------------------------------------------------------- one more


def _added(symbol: SymbolDef, row: Mapping[str, Any]) -> str:
    """Add a pin at the place that was given, or at the next free one on its side."""
    about = {key: row.get(key) for key in ("number", "name", "type", "side")}
    [drawn, *others] = read_pins([about])
    if others:
        raise KiCadError("Add each pin with a row of its own.")
    wanted = int(_length(row.get("unit") or 0, "unit"))
    units = [unit for unit in symbol.units if unit.style < 2 and unit.unit_number and wanted in (0, unit.unit_number)]
    if not units:
        raise KiCadError(f"{symbol.name} has no unit {wanted or 1} to add a pin to.")
    unit = next((unit for unit in units if unit.pins), units[0])
    pin = Pin(drawn.type, _one_of(row.get("style") or "line", STYLES, "style"), name=drawn.name, number=drawn.number)
    if row.get("x") is not None and row.get("y") is not None:
        pin.position = Position(*(_length(row.get(key) or 0, key) for key in ("x", "y", "angle")))
        pin.length = _length(row.get("length") or 2.54, "length")
    else:
        side = drawn.side or next(side for side, some in sides_of([DrawnPin(drawn.number, drawn.name, drawn.type)]).items() if some)
        _place(symbol, unit, pin, side)
    unit.pins.append(pin)
    return f"{pin.number} {pin.name} ({pin.electrical_type}) added at {pin.position.x:g}, {pin.position.y:g}"


def _body(symbol: SymbolDef, unit: SymbolUnit) -> Optional[List[SExpr]]:
    """Return the one rectangle that *unit* is drawn as."""
    found = [
        shape for one in symbol.units if one.unit_number in (0, unit.unit_number) and one.style < 2 and one.raw_tree
        for shape in find_all(one.raw_tree, "rectangle")
    ]
    return found[0] if len(found) == 1 else None


def _place(symbol: SymbolDef, unit: SymbolUnit, pin: Pin, side: str) -> None:
    """Put *pin* into the next free row or column on *side*, and make the body larger when there is none."""
    body = _body(symbol, unit)
    if body is None:
        raise KiCadError(f"The body of {symbol.name} is not one rectangle. Give x, y and angle for pin {pin.number}.")
    corners = [find(body, "start"), find(body, "end")]
    (left, right), (bottom, top) = (sorted(float(corner[at]) for corner in corners) for at in (1, 2))
    # KiCad counts y upwards in a symbol.  *along* is the axis that the pins of this side follow, and *way* where the next one goes.
    upright = side in ("left", "right")
    edge = {"left": left, "right": right, "top": top, "bottom": bottom}[side]
    out = -1 if side in ("left", "bottom") else 1
    others = [one for one in unit.pins if one.position.angle % 360 == _ANGLES[side]]
    pin.length = others[0].length if others else next((one.length for one in unit.pins), _GRID)
    first, last, way = (top, bottom, -1) if upright else (left, right, 1)
    taken = {round(one.position.y if upright else one.position.x, 2) for one in others}
    start = others[0].position if others else None
    # In line with the pins that are there, else on the grid.
    offset = (start.y if upright else start.x) % _GRID if start else 0.0
    grid = [round(offset + _GRID * n, 4) for n in range(math.floor((min(first, last) - offset) / _GRID) - 1, math.ceil((max(first, last) - offset) / _GRID) + 2)]
    inside = [at for at in (reversed(grid) if way < 0 else grid) if min(first, last) + 1 < at < max(first, last) - 1 and round(at, 2) not in taken]
    lowest = (min(taken) if way < 0 else max(taken)) if taken else None
    beyond = [at for at in inside if lowest is None or (at - lowest) * way > 0]
    if beyond or inside:
        at = (beyond or inside)[0]
    else:
        at = round((lowest if lowest is not None else first) + way * _GRID, 4)
        _grow(unit, corners, last, at + way * _GRID, upright)
    outer = edge + out * pin.length
    pin.position = Position(outer, at, _ANGLES[side]) if upright else Position(at, outer, _ANGLES[side])


def _grow(unit: SymbolUnit, corners: Sequence[List[SExpr]], edge: float, to: float, upright: bool) -> None:
    """Move the *edge* of the body, and the pins that end there, to *to*."""
    index = 2 if upright else 1
    for corner in corners:
        if abs(float(corner[index]) - edge) < 0.01:
            corner[index] = round(to, 4)
    angle = _ANGLES["bottom" if upright else "right"]
    for pin in unit.pins:
        if pin.position.angle % 360 == angle:
            pin.position = Position(
                pin.position.x + (0 if upright else to - edge), pin.position.y + (to - edge if upright else 0), pin.position.angle,
            )


def _on_one_place(symbol: SymbolDef) -> List[List[str]]:
    """Return the numbers of the pins that hide each other.  A supply is often drawn that way on purpose."""
    found = []
    for unit in symbol.units:
        places: Dict[Tuple[float, float], List[Pin]] = {}
        for pin in unit.pins if unit.style < 2 else ():
            places.setdefault((round(pin.position.x, 2), round(pin.position.y, 2)), []).append(pin)
        found += [[pin.number for pin in some] for some in places.values() if len({pin.name for pin in some}) > 1]
    return found


# -------------------------------------------------------------- footprint


def compare_with_footprint(symbol: SymbolDef, library: str | os.PathLike) -> Dict[str, Any]:
    """Say how the pins of *symbol* fit its footprint, and what KiCad calls the *library* that it is in."""
    folder = next((parent for parent in list(Path(library).resolve().parents)[:5] if any(parent.glob("*.kicad_pro"))), None)
    discovery = LibraryDiscovery(str(folder) if folder else None)
    answer: Dict[str, Any] = {}
    names = [
        entry.nickname for entry in discovery.list_symbol_libraries()
        if (path := entry.resolved_path(env={"KIPRJMOD": str(folder)} if folder else None)) and path.resolve() == Path(library).resolve()
    ]
    if names:
        answer["lib_id"] = f"{names[0]}:{symbol.name}"
    else:
        answer["note"] = (
            "KiCad does not have this library in its table yet. The user can add it with Preferences, Manage Symbol Libraries."
        )
    link = next((one.value for one in symbol.properties if one.key == "Footprint"), "")
    if not link:
        return {**answer, "footprint": "none is set"}
    nickname, _, name = link.partition(":")
    folder_of = discovery.resolve_footprint_library(nickname)
    file = folder_of / f"{name}.kicad_mod" if folder_of else None
    if file is None or not file.is_file():
        return {**answer, "footprint": f"{link} was not found"}
    check = check_pins_and_pads(serialize(symbol.to_tree()), file.read_text(encoding="utf-8"))
    if check is None:
        return answer
    answer["footprint"] = check.error() or check.warning() or f"{link} has a pad for every pin, and no others"
    return answer
