"""Finds the footprint in KiCad's libraries that is the same package as one from somewhere else.

CAD sites draw every package anew.  KiCad's own SOIC-8 is checked, has a 3D
model, and looks like the others on the board, so it is worth offering.  The
names only say where to look; the places of the pads decide.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..kicad_parser.footprint import footprint_node
from ..kicad_parser.library import is_from_kicad
from ..kicad_parser.sexpr import parse
from .library_index import LibraryIndex

#: How far a pad may be from the other one, in mm and as a part of the distance to the next pad.
#: The ends of the pads differ, since everyone has other rules for how much solder a pad needs.
_OFF, _OFF_SHARE = 0.5, 0.4
#: So many of KiCad's footprints are compared.
_MOST = 60
#: Made for other ways of soldering, or with something that not everyone wants.
_SPECIAL = re.compile(r"HandSolder|ThermalVias|Handsolder|_Pad|Clearance|HeatSink|TopEP", re.IGNORECASE)

#: One pad may have this many times the copper of the other one.
_LARGER = 2.5


@dataclass(frozen=True)
class PadPlace:
    x: float
    y: float
    #: Of the largest pad with this number.
    area: float


Point = Tuple[float, float]


def pad_places(footprint: str) -> Dict[str, PadPlace]:
    """Return where the pads are by number, the middle of those that share one."""
    pads: Dict[str, List[PadPlace]] = {}
    node = footprint_node(parse(footprint)) if footprint else None
    for pad in node or ():
        if not (isinstance(pad, list) and pad[:1] == ["pad"] and str(pad[1])):
            continue
        said = {item[0]: item[1:] for item in pad if isinstance(item, list) and item}
        if "at" in said:
            width, height = (*said.get("size", ()), 0, 0)[:2]
            pads.setdefault(str(pad[1]), []).append(PadPlace(float(said["at"][0]), float(said["at"][1]), float(width) * float(height)))
    return {
        number: PadPlace(sum(p.x for p in same) / len(same), sum(p.y for p in same) / len(same), max(p.area for p in same))
        for number, same in pads.items()
    }


def _centred(places: Dict[str, PadPlace]) -> Dict[str, Point]:
    x, y = (sum(getattr(place, axis) for place in places.values()) / len(places) for axis in "xy")
    return {number: (place.x - x, place.y - y) for number, place in places.items()}


def difference(ours: Dict[str, PadPlace], theirs: Dict[str, PadPlace]) -> Optional[float]:
    """Return how much two footprints differ, or ``None`` if they are not the same package.

    That is how far the pads are apart at most, in mm, in the turn that fits
    best, and a little more when one of them is much larger than the other.
    """
    if len(ours) < 2 or set(ours) != set(theirs):
        return None
    sizes = [sorted((place.area, theirs[number].area)) for number, place in ours.items()]
    larger = max(large / small if small else math.inf for small, large in sizes)
    if larger > _LARGER:  # a TO-252 is a SOT-223 with a larger tab
        return None
    a, turns = _centred(ours), [_centred(theirs)]
    for _ in range(3):
        turns.append({number: (-y, x) for number, (x, y) in turns[-1].items()})
    off = min(max(math.dist(a[number], turn[number]) for number in a) for turn in turns)
    points = list(a.values())
    step = min(math.dist(one, other) for index, one in enumerate(points) for other in points[index + 1:])
    return off + math.log2(larger) / 10 if off <= min(_OFF, step * _OFF_SHARE) else None


def _family(name: str) -> str:
    """Return the part of a footprint's name that says the package: ``SOT-23-5`` of ``SOT-23-5_L3.0-W1.7-P0.95``."""
    match = re.match(r"[A-Za-z]+[A-Za-z0-9]*(?:-[A-Za-z]*\d+)*", re.sub(r"^.*:", "", name).split("_")[0])
    return match[0] if match else ""


def find_same(footprint: str, name: str, package: str, index: LibraryIndex) -> str:
    """Return KiCad's footprint for the same package as ``library:name``, or ``""``.

    Args:
        footprint: The drawing to compare with.
        name:      Its name.
        package:   What the seller calls the package.
    """
    ours = pad_places(footprint)
    stock = {
        library["nickname"] for library in index.list_footprint_libraries()
        if is_from_kicad(library["uri"])
    }
    seen: Dict[str, Tuple[bool, bool, float, int]] = {}
    words = [_family(name), _family(package)]
    # What makers call UFQFPN or LQFN is a QFN in KiCad.
    words += [re.sub(r"^[A-Z]*(QFN|DFN|SON|QFP)", r"\1", word.upper().replace("QFPN", "QFN")) for word in words if word]
    # The names count the pins, sometimes without the pad in the middle.
    counts = (str(len(ours)), str(len(ours) - 1))
    for word in dict.fromkeys(filter(None, words)):
        for found in index.search_footprints(word, max_results=_MOST * 3)[:_MOST]:
            link = f"{found['library']}:{found['name']}"
            if found["library"] not in stock or link in seen or len(ours) > 3 and not any(c in found["name"] for c in counts):
                continue
            try:
                off = difference(ours, pad_places(Path(found["path"]).read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
            if off is not None:
                named = found["name"].startswith(word)
                seen[link] = (bool(_SPECIAL.search(found["name"])), not named, round(off, 1), len(found["name"]))
    return min(seen, key=lambda link: seen[link], default="")
