"""Where JLCPCB puts each part, and how far it turns it.

JLCPCB places a part by its own drawing of it.  That one is often turned
against KiCad's footprint, is measured from the middle of the part instead of
the footprint's origin, and on the back is turned the other way round.  A part
placed as KiCad writes it can end up a quarter turn off, or on its head.

The rules for it are in ``data/jlcpcb_rotations.csv``.  They are no more than
experience, so a list says what to look at in JLCPCB's preview.
"""

from __future__ import annotations

import csv
import io
import math
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Collection, List, Mapping, Optional, Sequence, Tuple

from ..kicad_parser.pcb import PCBBoard, PCBFootprint, PCBPad
from .circuit import reference_key

__all__ = ["Placement", "Rule", "checklist", "place_parts", "positions_csv", "rule_for"]

_RULES = Path(__file__).parent / "data" / "jlcpcb_rotations.csv"
#: Fields with which the user sets the angle to add to one part themselves.
_OWN_FIELDS = ("JLCPCB Rotation Offset", "JLC Rotation Offset", "FT Rotation Offset")
_LCSC = re.compile(r"C\d+")
#: Names in JLCPCB's own library have the size in them: SOIC-8_L4.9-W3.9-P1.27-LS6.0-BL.
_FROM_JLCPCB = re.compile(r"[-_]L\d+(\.\d+)?-W\d")
_YOURS, _SAME = "your field", "same footprint"


@dataclass(frozen=True)
class Rule:
    """How far to turn a part, and why."""

    pattern: str
    rotation: float
    offset: Tuple[float, float] = (0.0, 0.0)  #: in mm, before the part is turned
    checked: str = ""  #: when it was last seen right in JLCPCB's preview, as a date

    @property
    def is_sure(self) -> bool:
        return bool(self.checked) or self.pattern in (_YOURS, _SAME)


@lru_cache(maxsize=1)
def _rules() -> Tuple[Rule, ...]:
    lines = [line for line in _RULES.read_text(encoding="utf-8").splitlines() if not line.startswith("#")]
    return tuple(
        Rule(row["Pattern"], float(row["Rotation"]), (float(row["Offset X"]), float(row["Offset Y"])), row["Checked"])
        for row in csv.DictReader(lines)
    )


@lru_cache(maxsize=2048)
def rule_for(package: str, lcsc: str = "") -> Optional[Rule]:
    """Return the rule for a footprint, named without its library.

    A rule that fits the whole name wins over one for its beginning.  A rule
    for a single part only stands in for one of its package.  A footprint that
    was imported from JLCPCB's own library is what it places by.
    """
    if _FROM_JLCPCB.search(package):
        return Rule(_SAME, 0)
    packages = [rule for rule in _rules() if not _LCSC.fullmatch(rule.pattern)]
    found = next((rule for rule in packages if re.search(f"(?:{rule.pattern})$", package)), None)
    found = found or next((rule for rule in packages if re.search(rule.pattern, package)), None)
    if found and lcsc:
        return next((rule for rule in _rules() if rule.pattern == lcsc), found)
    return found


@dataclass(frozen=True)
class Placement:
    """One line of the position file."""

    reference: str
    value: str
    package: str
    lcsc: str
    side: str  #: ``"Top"`` or ``"Bottom"``
    x: float  #: middle of the part in mm, y points up
    y: float
    rotation: float
    kicad_rotation: float
    rule: Optional[Rule] = None
    first_pad: str = ""
    first_pad_at: Tuple[float, float] = (0.0, 0.0)
    #: Whether anyone could see that it is turned wrong.
    has_direction: bool = False


def _own_rule(footprint: PCBFootprint) -> Optional[Rule]:
    by_name = {name.casefold(): value for name, value in footprint.properties.items()}
    for name in _OWN_FIELDS:
        try:
            return Rule(_YOURS, float(by_name[name.casefold()].strip().rstrip("°")))
        except (KeyError, ValueError):
            continue
    return None


def _first_pad(footprint: PCBFootprint) -> Optional[PCBPad]:
    pads = {pad.number: pad for pad in reversed(footprint.pads) if pad.number}
    for number in ("1", "A1", "K"):
        if number in pads:
            return pads[number]
    return pads[min(pads, key=reference_key)] if pads else None


def _has_direction(footprint: PCBFootprint) -> bool:
    """True when the pads alone say that it matters how the part is turned."""
    pads = [pad for pad in footprint.pads if pad.number]
    if len(pads) != 2:
        return len(pads) > 2
    first, second = pads
    return (first.shape, first.width, first.height, first.type) != (second.shape, second.width, second.height, second.type)


def _place(row: Mapping[str, str], footprint: PCBFootprint, lcsc: str, polarised: bool) -> Placement:
    # The board counts y downwards from the corner of the sheet, the file up from its own origin.
    right, up = float(row["PosX"]) - footprint.position.x, float(row["PosY"]) + footprint.position.y
    middle, back = footprint.middle(), row["Side"] != "top"
    x, y, angle = middle.x + right, up - middle.y, float(row["Rot"])
    turned = 180 - angle if back else angle
    rule = _own_rule(footprint) or rule_for(row["Package"], lcsc)
    if rule and any(rule.offset):
        # The rules have y pointing down, as on the board.
        (dx, dy), by = rule.offset, math.radians(turned)
        across = dx * math.cos(by) + dy * math.sin(by)
        x += -across if back else across
        y += dx * math.sin(by) - dy * math.cos(by)
    first = _first_pad(footprint)
    return Placement(
        row["Ref"], row["Val"], row["Package"], lcsc, "Bottom" if back else "Top", round(x, 4), round(y, 4),
        round((turned + (rule.rotation if rule else 0)) % 360, 4) % 360, round(angle % 360, 4), rule,
        first.number if first else "",
        (round(first.position.x + right, 3), round(up - first.position.y, 3)) if first else (0.0, 0.0),
        polarised or _has_direction(footprint),
    )


def place_parts(
    rows: Sequence[Mapping[str, str]], board: PCBBoard, numbers: Mapping[str, str] | None = None,
    polarised: Collection[str] = (),
) -> List[Placement]:
    """Return where JLCPCB has to put the parts in *rows*, KiCad's position file.

    Args:
        numbers:   LCSC numbers by reference.
        polarised: References of parts with two pads that have a direction, such as diodes.
    """
    footprints = {footprint.reference: footprint for footprint in board.footprints}
    placed = []
    for row in rows:
        footprint = footprints.get(row["Ref"])
        if footprint is None:
            back, angle = row["Side"] != "top", float(row["Rot"])
            placed.append(Placement(
                row["Ref"], row["Val"], row["Package"], "", "Bottom" if back else "Top", float(row["PosX"]),
                float(row["PosY"]), (180 - angle if back else angle) % 360, angle % 360,
            ))
            continue
        placed.append(_place(row, footprint, (numbers or {}).get(row["Ref"], ""), row["Ref"] in polarised))
    return sorted(placed, key=lambda one: reference_key(one.reference))


def positions_csv(placed: Sequence[Placement]) -> str:
    """Return the position file with the columns JLCPCB reads."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation"])
    for one in placed:
        writer.writerow([one.reference, f"{one.x:.4f}", f"{one.y:.4f}", one.side, f"{one.rotation:g}"])
    return out.getvalue()


def _why(one: Placement) -> Tuple[str, str]:
    """Return what turned a part, and since when that is known to be right."""
    if one.rule is None:
        return "no rule for this package", "never"
    turned = f"{one.rule.rotation:+g}°"
    if one.rule.pattern == _YOURS:
        return f"{turned}, set by you in a field", "-"
    if one.rule.pattern == _SAME:
        return "not needed, the footprint is JLCPCB's", "-"
    about = f"for {one.lcsc}" if one.rule.pattern == one.lcsc else "for this package"
    return f"{turned} {about}", one.rule.checked or "never"


def checklist(placed: Sequence[Placement], board_name: str) -> str:
    """Return what to look at in JLCPCB's preview, as Markdown."""
    parts = [one for one in placed if one.has_direction]
    lines = [
        f"# Check the placement of {board_name}", "",
        "JLCPCB shows how it will place the parts after you uploaded the parts list and the position file. "
        "Look at each part below there before you pay, zoomed in: every leg must be on its pad, and the mark of pin 1 "
        "(or of the cathode, or the +) must be where pad 1 is on your board.", "",
        "If one is turned wrong, set the field `JLCPCB Rotation Offset` of its symbol to the angle that is "
        "missing in total, for example `90`, update the board from the schematic and make the files again.", "",
        "Positions are in mm from the same origin as in the position file, with y pointing up.", "",
    ]
    for side in ("Top", "Bottom"):
        on_side = [one for one in parts if one.side == side]
        if not on_side:
            continue
        lines += [
            f"## {side}", "",
            "| Part | Value | Package | LCSC | Angle in the file | Turned | Rule last seen right | Pad | x | y |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        for one in on_side:
            turned, checked = _why(one)
            cells = [
                one.reference, one.value, one.package, one.lcsc or "-", f"{one.rotation:g}°", turned, checked,
                one.first_pad or "-", *(f"{value:g}" for value in one.first_pad_at),
            ]
            lines.append("| " + " | ".join(cell.replace("|", "\\|") for cell in cells) + " |")
        lines.append("")
    if left := len(placed) - len(parts):
        lines += [f"{left} more part{'s' if left > 1 else ''} without a direction, such as resistors, are not listed.", ""]
    return "\n".join(lines)
