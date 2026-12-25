"""How a board differs from its schematic, and which other footprints a part could have.

The comparison is quick and only says what the user wants to know before an
update.  KiCad itself makes the update, see :data:`~.board_edits.SYNC`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Collection, Dict, List, Set

from ..kicad_parser.pcb import PCBBoard, PCBFootprint
from .circuit import Circuit, Part, reference_key

#: So many pads are named, more are counted.
_NAMED = 3
#: Footprints that are for another way of soldering, or need more of the board.
_SPECIAL = re.compile(r"HandSolder|WaveSolder|ThermalVias|Clearance|HeatSink|TopEP|_Pad\d", re.IGNORECASE)
_PAD = re.compile(r'\(pad\s+(?:"([^"]*)"|([^\s()]+))')


@dataclass
class BoardDifference:
    """What an update from the schematic would do to a board."""

    #: Parts of the schematic that the board does not have.
    new: List[Dict[str, str]] = field(default_factory=list)
    #: Those of them that cannot be added, since they have no footprint.
    without_footprint: List[Dict[str, str]] = field(default_factory=list)
    #: Parts on the board that are not in the schematic.
    gone: List[Dict[str, str]] = field(default_factory=list)
    #: Parts that are not like in the schematic, with what is different.
    changed: List[Dict[str, Any]] = field(default_factory=list)
    same: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "new": self.new, "without_footprint": self.without_footprint, "gone": self.gone, "changed": self.changed,
            "same": self.same,
        }


def _net(name: str) -> str:
    return "" if name.startswith("unconnected-") else name


def _what_differs(part: Part, footprint: PCBFootprint) -> List[str]:
    said = []
    if part.footprint and footprint.name and part.footprint != footprint.name:
        said.append(f"footprint {_short(footprint.name)} becomes {_short(part.footprint)}")
    if part.value != footprint.value:
        said.append(f"value {footprint.value or 'none'} becomes {part.value or 'none'}")
    nets = {pin.number: _net(pin.net) for pin in part.pins}
    moved = sorted(
        {(pad.number, nets[pad.number]) for pad in footprint.pads if pad.number in nets and _net(pad.net) != nets[pad.number]},
        key=lambda entry: reference_key(entry[0]),
    )
    if len(moved) > _NAMED:
        said.append(f"{len(moved)} pads get another net")
    else:
        said += [f"pad {number} goes to {net}" if net else f"pad {number} is not connected any more" for number, net in moved]
    return said


def _short(link: str) -> str:
    return link.partition(":")[2] or link


def compare_with_schematic(circuit: Circuit, board: PCBBoard) -> BoardDifference:
    """Say what *board* does not have as the schematic *circuit* has it."""
    found = BoardDifference()
    there = {footprint.reference: footprint for footprint in board.footprints if footprint.reference}
    wanted = {name: part for name, part in circuit.parts.items() if part.on_board and not name.startswith("#")}
    for name in sorted(wanted, key=reference_key):
        part = wanted[name]
        about = {"reference": name, "value": part.value, "footprint": _short(part.footprint)}
        if name not in there:
            (found.new if part.footprint else found.without_footprint).append(about)
        elif differs := _what_differs(part, there[name]):
            found.changed.append({**about, "what": differs})
        else:
            found.same += 1
    found.gone = [
        {"reference": name, "value": there[name].value, "footprint": _short(there[name].name)}
        for name in sorted(there, key=reference_key) if name not in wanted and not there[name].board_only
    ]
    return found


# ------------------------------------------------------- other footprints


def pads_of(footprint: str) -> Set[str]:
    """Return the numbers of the pads in the text of a footprint file."""
    return {quoted or plain for quoted, plain in _PAD.findall(footprint)} - {""}


def other_footprints(current: str, pads: Collection[str], index: Any, words: str = "", limit: int = 60) -> List[Dict[str, str]]:
    """Return footprints of the libraries that have the pads of a part, by name.

    Args:
        current: The footprint that the part has, as ``library:name``.
        pads:    The numbers of its pads.
        words:   Look for these in all libraries.  Without them, what is next to
                 the current one in its library is offered.
    """
    library, _, name = current.partition(":")
    if words.strip():
        found = index.search_footprints(words, max_results=400)
    else:
        kind = re.match(r"[A-Za-z]+", name)
        found = [one for one in index.list_library(library, "footprint", max_results=5_000)
                 if len(pads) > 3 or not kind or one["name"].startswith(kind[0])]
    count = re.compile(rf"(?<!\d){len(pads)}(?!\d)")
    fitting: List[Dict[str, str]] = []
    for one in found:
        link = f"{one['library']}:{one['name']}"
        # Reading thousands of files takes seconds, and the names count the pins.
        if link == current or len(pads) > 3 and not words.strip() and not count.search(one["name"]):
            continue
        try:
            text = Path(one["path"]).read_text(encoding="utf-8")
        except OSError:
            continue
        if pads_of(text) == set(pads):
            fitting.append({"link": link, "name": one["name"], "library": one["library"]})
    if words.strip():
        fitting.sort(key=lambda one: one["library"] != library)  # another resistor before a capacitor of the size
    else:
        fitting.sort(key=lambda one: (bool(_SPECIAL.search(one["name"])), [
            int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", one["name"])
        ]))
    return fitting[:limit]
