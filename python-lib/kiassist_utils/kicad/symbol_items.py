"""What the edits of a schematic share: finding pins and changing placed symbols."""

from __future__ import annotations

from typing import Any, Dict, Optional, Sequence, Tuple

from .geometry import Box, Pin, turned
from .layout import TextPlace
from .session import KiCadError


class EditError(KiCadError):
    """An edit that cannot be made, said so that the model can correct it."""


#: A pin by the reference of its part and its number.
PinKey = Tuple[str, str]
PinNets = Dict[PinKey, str]

#: The shapes of a label by their number in KiCad's API.
SHAPES = {"input": 1, "output": 2, "bidirectional": 3, "tri_state": 4, "passive": 5}


def power_types() -> Tuple[int, ...]:
    from kipy.proto.schematic import schematic_types_pb2 as types

    return tuple(
        number for name, number in types.SchematicSymbolType.items() if "POWER" in name
    )


def _functions(name: str) -> Tuple[str, ...]:
    """Return ``AREF`` and ``PB0`` for a pin called ``AREF/PB0``.

    A single letter says too little, as in ``I/O``, and a name that begins with a slash is active low.
    """
    functions = tuple(name.split("/"))
    return functions if len(functions) > 1 and min(map(len, functions)) > 1 else ()


def pick_pin(pins: Sequence[Pin], part: str, wanted: str, *, by_function: bool = True) -> int:
    """Return the index of the pin with this number, or else with this name, or else with this as one of its functions.

    ``RESET`` does not find ``~{RESET}``: who leaves the bar out may expect the other level.
    """
    ways = [lambda p: p.number == wanted, lambda p: p.name == wanted]
    if by_function and not wanted.isdigit():  # a number is that of a pin that is not there
        ways.append(lambda p: wanted in _functions(p.name))
    for fits in ways:
        found = [index for index, pin in enumerate(pins) if fits(pin)]
        if len({pins[index].position for index in found}) == 1:
            return found[0]
        if found:
            numbers = ", ".join(pins[index].number for index in found)
            raise EditError(f"{part} has several pins named {wanted}. Use the number: {numbers}.")
    listing = ", ".join(f"{p.number} ({p.name})" if p.name and p.name != "~" else p.number for p in pins[:80])
    raise EditError(f"{part} has no pin {wanted!r} on a placed unit. Its pins are {listing}.")


def quarter_turns(rotation: float) -> int:
    if rotation % 90:
        raise EditError("rotation must be 0, 90, 180 or 270.")
    return int(rotation // 90) % 4


def turned_box(box: Box, turns: int) -> Box:
    return Box.around(turned(p, turns) for p in ((box.left, box.top), (box.right, box.bottom)))


def place_text(symbol: Any, field_name: str, place: TextPlace) -> None:
    """Put a field where *place* says, level however the symbol is turned."""
    from kipy.geometry import Vector2

    transform = symbol.transform
    turns = max(transform.orientation - 1, 0), transform.mirror_x, transform.mirror_y
    angle = 90 if turns[0] % 2 else 0
    # The way the text runs from its anchor when it is aligned left.
    runs_right = turned(turned((1, 0), angle // 90), *turns) == (1, 0)
    align = {"left": 1, "center": 2, "right": 3}[place.align]
    field = getattr(symbol, field_name)
    text = field.text
    attributes = text.attributes
    attributes.angle = angle
    attributes.horizontal_alignment = align if runs_right else 4 - align
    attributes.vertical_alignment = 2
    text.attributes = attributes
    text.position = Vector2.from_xy(place.x, place.y)
    field.text = text
    setattr(symbol, field_name, field)


def set_text(symbol: Any, field_name: str, text: str) -> None:
    field = getattr(symbol, field_name)
    content = field.text
    content.value = text
    field.text = content
    setattr(symbol, field_name, field)


def shift(symbol: Any, dx: int, dy: int) -> None:
    """Move the texts of a placed symbol, which do not follow it on their own."""
    from kipy.geometry import Vector2

    def shifted(field: Any) -> Any:
        content = field.text
        content.position = Vector2.from_xy(content.position.x + dx, content.position.y + dy)
        field.text = content
        return field

    for name in ("reference_field", "value_field", "footprint_field", "datasheet_field", "description_field"):
        setattr(symbol, name, shifted(getattr(symbol, name)))
    symbol.user_fields = [shifted(field) for field in symbol.user_fields]


def set_mirror(symbol: Any, mirror: str) -> bool:
    if mirror not in ("x", "y", "none"):
        raise EditError("mirror must be x, y or none.")
    transform = symbol.transform
    transform.mirror_x, transform.mirror_y = mirror == "x", mirror == "y"
    symbol.transform = transform
    return True


def set_fields(
    symbol: Any, *, value: Optional[str], footprint: Optional[str], fields: Optional[Dict[str, str]], dnp: Optional[bool],
) -> bool:
    """Set the given fields and return whether there were any."""
    from kipy.schematic_types import SchematicField

    given = dict(fields or {})
    named = {"value": "value_field", "footprint": "footprint_field", "datasheet": "datasheet_field", "description": "description_field"}
    if value is not None:
        given["Value"] = value
    if footprint is not None:
        given["Footprint"] = footprint
    user = {field.name: field for field in symbol.user_fields}
    for name, text in given.items():
        if name.lower() == "reference":
            raise EditError("Change the reference with new_reference.")
        if name.lower() == "footprint" and text and ":" not in text:
            raise EditError(f"footprint must be LIBRARY:FOOTPRINT, not {text!r}.")
        if name.lower() in named:
            set_text(symbol, named[name.lower()], str(text))
            continue
        field = user.get(name)
        if field is None:
            field = SchematicField()
            field.name = name
            field.visible = False
            content = field.text
            content.position = symbol.position
            field.text = content
        content = field.text
        content.value = str(text)
        field.text = content
        user[name] = field
    symbol.user_fields = list(user.values())
    if dnp is not None:
        attributes = symbol.attributes
        attributes.do_not_populate = dnp
        symbol.attributes = attributes
    return bool(given) or dnp is not None
