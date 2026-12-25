"""Compares a part with the one that a library already has, and brings that one up to date.

A symbol, its footprint and its 3D model belong together, so there is one
question for all three: use the one that is there, complete it, replace it, or
keep both.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional, Tuple

from ..kicad.session import KiCadError
from ..kicad_parser.library import LibraryDiscovery
from ..kicad_parser.sexpr import parse
from ..kicad_parser.symbol_lib import SymbolDef
from .loaded_part import Drawing, LoadedPart, fields_of, library_footprint, library_symbol
from .models import FieldSet
from .part_library import Target, look_up
from .pin_pads import footprint_pad_numbers

_FIELDS = (
    ("datasheet", "Datasheet"), ("mpn", "Part number"), ("manufacturer", "Manufacturer"), ("lcsc_pn", "LCSC number"),
    ("digikey_pn", "Digi-Key number"), ("mouser_pn", "Mouser number"), ("description", "Description"),
)


@dataclass
class Comparison:
    """What is different between the part that is there and a new one of the same name."""

    #: The one that is there, as ``library:name``.
    there: str
    #: What it is about, theirs, the new one's, and if theirs has a problem.
    rows: List[Tuple[str, str, str, bool]] = field(default_factory=list)
    #: What the new one can add.
    adds: List[str] = field(default_factory=list)
    same_pins: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "there": self.there, "adds": self.adds, "same_pins": self.same_pins,
            "rows": [{"what": what, "yours": yours, "this": this, "problem": problem} for what, yours, this, problem in self.rows],
        }


def existing_part(this: LoadedPart, target: Target) -> Optional[LoadedPart]:
    """Return the part in the libraries of *target* that has the name of *this*, or ``None``."""
    there, discovery = look_up(this.name, target), LibraryDiscovery(project_dir=target.project)
    if not this.symbol and there.footprint and target.footprints:
        link = f"{target.footprints.nickname}:{there.name}"
        text = (target.footprints.path / f"{there.name}.kicad_mod").read_text(encoding="utf-8")
        return LoadedPart(there.name, FieldSet(), Drawing(""), Drawing(text, link, link), source=link)
    if not this.symbol or not there.symbol or target.symbols is None:
        return None
    # The library may be new, and in none of KiCad's lists yet.
    known = discovery.resolve_symbol_library(target.symbols.nickname)
    if known is None or not known.exists():
        raise KiCadError(f"KiCad does not know the library {target.symbols.nickname}, although it has a part {there.name}.")
    drawing, symbol = library_symbol(f"{target.symbols.nickname}:{there.name}", discovery)
    fields, names = fields_of(symbol)
    footprint = Drawing("")
    if ":" in fields.footprint:
        try:
            footprint = library_footprint(fields.footprint, discovery, str(target.project) if target.project else None)
        except KiCadError:
            pass  # its library is gone
    return LoadedPart(there.name, fields, drawing, footprint, source=drawing.link, names=names)


def _pins(symbol: str) -> Dict[str, str]:
    tree = parse(symbol) if symbol else []
    if tree and tree[0] == "kicad_symbol_lib":
        tree = next((item for item in tree if isinstance(item, list) and item[:1] == ["symbol"]), [])
    return {pin.number: pin.name for pin in SymbolDef.from_tree(tree).pins()} if tree else {}


def _model(part: LoadedPart) -> str:
    if part.footprint.models:
        return "found"
    names_one = part.footprint and any(isinstance(node, list) and node[:1] == ["model"] for node in parse(part.footprint.text))
    return "KiCad cannot find it" if names_one else "none"


def compare(yours: LoadedPart, this: LoadedPart) -> Comparison:
    """Say how *this* differs from the part of the same name that is there."""
    result = Comparison(yours.symbol.link or yours.footprint.link)
    pins, new_pins = _pins(yours.symbol.text), _pins(this.symbol.text)
    pads, new_pads = (footprint_pad_numbers(part.footprint.text) if part.footprint else set() for part in (yours, this))
    result.same_pins = pins == new_pins
    counts = f"{len(pins)} and {len(pads)}", f"{len(new_pins)} and {len(new_pads)}"
    if result.same_pins and pads == new_pads:
        result.rows.append(("Pins and pads", counts[0], "the same", False))
    else:
        same_numbers = set(pins) == set(new_pins) and pads == new_pads
        result.rows.append(("Pins and pads", counts[0], "other names" if same_numbers else counts[1] if counts[0] != counts[1] else "other numbers", False))
    if not yours.footprint:
        result.rows.append(("Footprint", "none", "there" if this.footprint else "none", bool(this.footprint)))
        if this.footprint:
            result.adds.append("footprint")
    elif this.footprint and yours.linked_footprint != this.linked_footprint:
        result.rows.append(("Footprint", yours.linked_footprint, this.linked_footprint or this.footprint.source or "its own", False))
    models = _model(yours), _model(this)
    if models[0] != models[1]:
        better = bool(this.footprint.models) and not yours.footprint.models
        result.rows.append(("3D model", *models, better))
        if better:
            result.adds.append("3D model")
    for attribute, what in _FIELDS:
        old, new = (text if text != "~" else "" for text in (getattr(yours.fields, attribute), getattr(this.fields, attribute)))
        if new and old != new:
            result.rows.append((what, old or "none", new, not old))
            if not old:
                result.adds.append(what[0].lower() + what[1:] if not what.startswith(("LCSC", "Digi", "Mouser")) else what)
    return result


def completed(yours: LoadedPart, this: LoadedPart) -> LoadedPart:
    """Return the part that is there, with what it lacks taken from *this*.  Its pins stay as they are."""
    result = LoadedPart(
        yours.name, replace(yours.fields, extra=dict(yours.fields.extra)), replace(yours.symbol), replace(yours.footprint),
        names=dict(yours.names),
    )
    result.take_from(this, [what for what in yours.missing() if what != "symbol"])
    if not yours.footprint or result.footprint.models != yours.footprint.models:
        if this.linked_footprint and not yours.footprint:
            return result  # it can name the one in KiCad's libraries as well
        result.copy_footprint = True
    return result
