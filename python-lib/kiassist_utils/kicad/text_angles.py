"""Keeps the angles that the texts of a board have.

KiCad 11.0 takes the angle of a text from its API and also says it back, but it
draws and saves the text at the angle of its part, or lying when it belongs to
no part.  So a part that is only locked gets its reference turned, and a text
that was asked for upright lies down.  In the file the angle can be put right.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, NamedTuple, Optional

from .changeset import ChangeSet, Item, Snapshot
from .circuit import reference_key

__all__ = ["about_open_board", "keep_angles"]

#: A text by its id, or the place before it that says where a text is.
_PLACE_OR_ID = re.compile(r'\(at (-?[\d.]+) (-?[\d.]+)(?: (-?[\d.]+))?\)|\(uuid "([^"]+)"\)')


#: How many texts are named.
_SHOWN = 8


class _Text(NamedTuple):
    id: str
    angle: float  #: that it has to have
    drawn: float  #: that KiCad gives it
    seen: bool  #: printed on the board
    alike: float  #: texts that are kept upright look the same after half a turn

    def is_turned(self, by: float) -> bool:
        return _differ(self.angle, self.drawn, by)


def _differ(angle: float, other: float, by: float = 360.0) -> bool:
    off = (angle - other) % by
    return min(off, by - off) > 0.01


def _texts(item: Item) -> Iterator[_Text]:
    """Return the texts of a part, or the text that *item* is."""
    from kipy.proto.board.board_types_pb2 import BoardLayer

    printed = (BoardLayer.BL_F_SilkS, BoardLayer.BL_B_SilkS)
    wrapper = item.wrapper
    if item.kind == "FootprintInstance":
        drawn = wrapper.orientation.degrees
        fields = (wrapper.reference_field, wrapper.value_field, wrapper.datasheet_field, wrapper.description_field)
        texts = [(field.text, field.visible) for field in fields]
        for one in wrapper.definition.items:
            if hasattr(one, "text") and hasattr(one, "visible"):
                texts.append((one.text, one.visible))
            elif type(one).__name__ == "BoardText":
                texts.append((one, True))
    elif item.kind == "BoardText":
        drawn, texts = 0.0, [(wrapper, True)]
    else:
        return
    for text, visible in texts:
        attributes = text.attributes
        yield _Text(
            text.proto.id.value, attributes.angle, drawn, bool(visible) and text.layer in printed,
            180.0 if attributes.keep_upright else 360.0,
        )


def keep_angles(document: Any, path: Path, board: Snapshot) -> bool:
    """Give the texts that KiCad turned back the angles that they have to have.

    Args:
        document: A board without a window, which is saved in *path* and loaded again if needed.
        board:    What is on it.  Parts that were sent to KiCad as they were are not seen as changed, but turned too.

    Returns:
        Whether it was loaded again.
    """
    own: Dict[str, float] = {text.id: text.angle for item in board.values() for text in _texts(item) if text.is_turned(360.0)}
    if not own:
        return False
    document.save()
    content = path.read_text(encoding="utf-8")
    right = _with_angles(content, own)
    if right is None:
        return False
    path.write_text(right, encoding="utf-8", newline="\n")
    document.revert()
    return True


def _with_angles(content: str, angles: Mapping[str, float]) -> Optional[str]:
    """Return a board file with these angles of texts, by id, or ``None`` when it has them already."""
    parts, done, place = [], 0, None
    for found in _PLACE_OR_ID.finditer(content):
        if found[4] is None:
            place = found
        elif found[4] in angles and place:
            if _differ(angle := angles[found[4]], float(place[3] or 0)):
                parts += [content[done:place.start()], f"(at {place[1]} {place[2]} {round(angle % 360, 6):g})"]
                done = place.end()
            place = None
    return "".join([*parts, content[done:]]) if parts else None


def about_open_board(changes: ChangeSet) -> str:
    """Say which texts on the silkscreen KiCad turns when *changes* go into a board that is open in its editor.

    There nobody can put the angles right, as the file is not read again.
    """
    found: List[str] = []
    for item in (*changes.created, *(after for _, after in changes.updated)):
        for text in _texts(item):
            if text.seen and text.is_turned(text.alike):
                if item.kind == "BoardText":
                    found.append(f"\u201c{' '.join(item.wrapper.value.split())[:40]}\u201d")
                else:
                    found.append(item.wrapper.reference_field.text.value)
    if not found:
        return ""
    names = sorted(dict.fromkeys(found), key=reference_key)
    more = f" and {len(names) - _SHOWN} more" if len(names) > _SHOWN else ""
    return (
        "In an open board KiCad 11.0 turns these texts to the angle of their part, or lays them flat: "
        f"{', '.join(names[:_SHOWN])}{more}. With the board closed in KiCad they get the right angle."
    )
