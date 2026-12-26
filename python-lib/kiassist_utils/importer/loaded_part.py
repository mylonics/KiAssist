"""A part that the user looks at before it is saved: what it has, where that is from, and what they changed.

A part comes from a number, a file, a library or a few values.  After that it
does not matter where it came from: its symbol and its footprint can each be
exchanged for another one, its name and fields can be changed, and
:meth:`LoadedPart.component` is what gets saved.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from ..kicad.session import KiCadError
from ..kicad_parser.footprint import footprint_node
from ..kicad_parser.library import LibraryDiscovery, find_model
from ..kicad_parser.sexpr import parse, serialize
from ..kicad_parser.symbol_lib import SymbolDef, SymbolLibrary
from .field_normalizer import normalize_field_name, normalize_fields
from .models import FieldSet, ImportedComponent
from .pin_pads import PinPadCheck, check_pins_and_pads
from .simple_parts import SimplePart

#: Fields that KiCad itself has, and where they are kept.
_ALWAYS = {"Value": "value", "Description": "description", "Datasheet": "datasheet"}
#: Fields that KiAssist knows: where they are kept, and what they are.
KNOWN_FIELDS: Dict[str, Tuple[str, str]] = {
    "MF": ("manufacturer", "Manufacturer"),
    "MPN": ("mpn", "Manufacturer’s part number"),
    "LCSC": ("lcsc_pn", "LCSC number"),
    "DKPN": ("digikey_pn", "Digi-Key number"),
    "MSPN": ("mouser_pn", "Mouser number"),
    "Package": ("package", "Package"),
}
#: Names that a field of the user cannot have, because KiCad has them.
RESERVED_FIELDS = frozenset({"Reference", "Footprint", *_ALWAYS})


# ------------------------------------------------------- what goes on a symbol


@dataclass(frozen=True)
class FieldRule:
    """One line of the user's list of fields for new parts."""

    name: str
    used: bool = True
    #: The field of :data:`KNOWN_FIELDS` that has this name here, or ``""`` for one of the user's own.
    known: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "used": self.used, "known": self.known, "about": KNOWN_FIELDS[self.known][1] if self.known else ""}


#: What new parts get when the user did not say anything else.
USUAL_FIELDS = tuple(FieldRule(name, name in ("MF", "MPN", "LCSC", "DKPN"), name) for name in KNOWN_FIELDS)


def read_rules(saved: Any) -> List[FieldRule]:
    """Return the user's list of fields, as :func:`write_rules` or an earlier version of KiAssist saved it."""
    rules: Dict[str, FieldRule] = {}
    for entry in saved if isinstance(saved, list) else ():
        name = str(entry.get("key", "")).strip() if isinstance(entry, dict) else ""
        if not name or name in RESERVED_FIELDS or name.lower() in {rule.name.lower() for rule in rules.values()}:
            continue
        known = str(entry.get("known", normalize_field_name(name)))
        known = known if known in KNOWN_FIELDS and not any(rule.known == known for rule in rules.values()) else ""
        rules[name] = FieldRule(name, str(entry.get("enabled", True)).lower() == "true", known)
    if not rules:
        return list(USUAL_FIELDS)
    there = {rule.known for rule in rules.values()}
    return [*rules.values(), *(replace(rule, used=False) for rule in USUAL_FIELDS if rule.known not in there)]


def write_rules(rules: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Return a list of fields as it is saved.

    Raises:
        ValueError: A name is missing, there twice, or one of KiCad's.
    """
    saved: List[Dict[str, Any]] = []
    for rule in rules:
        name = " ".join(str(rule.get("name", "")).split())
        if not name:
            raise ValueError("Every field needs a name.")
        if name.capitalize() in RESERVED_FIELDS:
            raise ValueError(f"KiCad has the field {name.capitalize()} already. Every part gets it.")
        if name.lower() in {entry["key"].lower() for entry in saved}:
            raise ValueError(f"There are two fields {name}.")
        saved.append({"key": name, "enabled": bool(rule.get("used", True)), "known": str(rule.get("known", ""))})
    return saved


# ------------------------------------------------------------------- drawings


@dataclass
class Drawing:
    """A symbol or a footprint."""

    text: str
    #: Its name in a library that KiCad knows, ``library:name``.  Then that one is used, and no copy.
    link: str = ""
    #: Where it is from, in words.
    source: str = ""
    #: For a footprint: the files of its 3D model.
    models: List[Path] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.text)


def library_symbol(link: str, discovery: LibraryDiscovery) -> Tuple[Drawing, SymbolDef]:
    """Return the symbol ``library:name`` of KiCad's libraries."""
    library, _, name = link.partition(":")
    path = discovery.resolve_symbol_library(library)
    try:
        symbol = SymbolLibrary.load_only(path, name).standalone(name) if path else None
    except (OSError, ValueError) as exc:
        raise KiCadError(f"The library {library} could not be read: {exc}") from exc
    if symbol is None:
        raise KiCadError(f"The symbol {link} was not found.")
    return Drawing(serialize(symbol.to_tree()), link, link), symbol


def library_footprint(link: str, discovery: LibraryDiscovery, project_dir: Optional[str]) -> Drawing:
    """Return the footprint ``library:name`` of KiCad's libraries, with its 3D model."""
    library, _, name = link.partition(":")
    folder = discovery.resolve_footprint_library(library) if name else None
    file = folder / f"{name}.kicad_mod" if folder else None
    if file is None or not file.is_file():
        raise KiCadError(f"The footprint {link} was not found.")
    node = footprint_node(parse(file.read_text(encoding="utf-8")))
    if node is None:
        raise KiCadError(f"The footprint {link} could not be read.")
    named = [str(item[1]) for item in node if isinstance(item, list) and item[:1] == ["model"] and len(item) > 1]
    models = [model for model in (find_model(model, folder, project_dir) for model in named) if model]
    return Drawing(serialize(node, number_precision=6), link, link, models)


# ------------------------------------------------------------------- the part


@dataclass
class LoadedPart:
    """A part that is not saved yet."""

    name: str
    fields: FieldSet
    symbol: Drawing
    footprint: Drawing
    #: Have the files of the 3D model, and are deleted with the part.
    folders: List["TemporaryDirectory[str]"] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    #: Where it is from, in words: ``"LIB_LM358DR.zip"``.
    source: str = ""
    #: Other footprints that came with it, by name.
    footprints: Dict[str, str] = field(default_factory=dict)
    #: Fields that are known but do not go onto the symbol.
    left_out: Set[str] = field(default_factory=set)
    #: What the user calls the fields that KiAssist knows.
    names: Dict[str, str] = field(default_factory=dict)
    #: Copy a footprint of KiCad's libraries with the part instead of using it from there.
    copy_footprint: bool = False
    #: It is from a library that KiCad knows, and gets placed from there without a copy.
    keep: bool = False
    simple: Optional[SimplePart] = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])

    def __post_init__(self) -> None:
        self.own_symbol, self.own_footprint = self.symbol, self.footprint

    @classmethod
    def of(cls, part: ImportedComponent, rules: Sequence[FieldRule] = USUAL_FIELDS, source: str = "", **more: Any) -> "LoadedPart":
        """Return a part with the drawings and fields of *part*, of which the user's list says what is used."""
        loaded = cls(
            part.name, part.fields, Drawing(part.symbol_sexpr, source=source),
            Drawing(part.footprint_sexpr, source=source, models=[Path(model) for model in part.model_paths]), source=source, **more,
        )
        loaded.follow(rules)
        return loaded

    def follow(self, rules: Sequence[FieldRule]) -> None:
        """Name and choose the fields as the user's list says.  What it does not name is left out."""
        self.names = {rule.known: rule.name for rule in rules if rule.known}
        own = {rule.name for rule in rules if not rule.known}
        used = {rule.name for rule in rules if rule.used}
        for name in own:
            self.fields.extra.setdefault(name, "")
        self.left_out = {name for name in (*(self.names.get(key, key) for key in KNOWN_FIELDS), *self.fields.extra) if name not in used}

    # -------------------------------------------------------------- fields

    def rows(self) -> List[Dict[str, Any]]:
        """Return the fields in the order to show them."""
        rows = [{"name": name, "value": self._get(name), "used": True, "about": ""} for name in _ALWAYS]
        for key, (_, about) in KNOWN_FIELDS.items():
            name = self.names.get(key, key)
            rows.append({"name": name, "value": self._get(name), "used": name not in self.left_out, "about": about})
        rows += [
            {"name": name, "value": value, "used": name not in self.left_out, "about": ""}
            for name, value in self.fields.extra.items()
        ]
        return [row for row in rows if row["value"] or row["used"]]

    def _attribute(self, name: str) -> str:
        if name in _ALWAYS:
            return _ALWAYS[name]
        return next((attribute for key, (attribute, _) in KNOWN_FIELDS.items() if self.names.get(key, key) == name), "")

    def _get(self, name: str) -> str:
        attribute = self._attribute(name)
        text = getattr(self.fields, attribute) if attribute else self.fields.extra.get(name, "")
        return "" if text == "~" else text

    def change(
        self, name: Optional[str] = None, fields: Optional[Mapping[str, Optional[str]]] = None,
        used: Optional[Mapping[str, bool]] = None,
    ) -> None:
        """Take over what the user wrote.

        Args:
            fields: New texts by the name of the field.  ``None`` removes one of the user's own.
            used:   Whether a field goes onto the symbol.
        """
        if name is not None:
            if not name.strip():
                raise KiCadError("The part needs a name.")
            self.name = name.strip()
        for key, text in (fields or {}).items():
            key = " ".join(key.split())
            attribute = self._attribute(key)
            if attribute:
                setattr(self.fields, attribute, (text or "").strip())
            elif text is None:
                self.fields.extra.pop(key, None)
                self.left_out.discard(key)
            elif not key or key.capitalize() in RESERVED_FIELDS:
                raise KiCadError(f"A field cannot be called “{key}”.")
            else:
                self.fields.extra[key] = text.strip()
                self.left_out.discard(key)
        for key, wanted in (used or {}).items():
            (self.left_out.discard if wanted or key in _ALWAYS else self.left_out.add)(key)

    def add_numbers(self, numbers: Mapping[str, str]) -> None:
        """Fill in what a shop says about the part, by the names of :class:`~.models.FieldSet`."""
        for key, text in numbers.items():
            if text:
                setattr(self.fields, key, text)

    # ------------------------------------------------------------ drawings

    def check(self) -> Optional[PinPadCheck]:
        """Compare the pins with the pads, or return ``None`` when one of the drawings is missing."""
        return check_pins_and_pads(self.symbol.text, self.footprint.text) if self.symbol and self.footprint else None

    def missing(self) -> List[str]:
        """Return what the part does not have."""
        there = {"symbol": self.symbol, "footprint": self.footprint, "3D model": self.footprint.models}
        return [what for what, drawing in there.items() if not drawing]

    def take_from(self, other: "LoadedPart", what: Sequence[str]) -> None:
        """Take drawings of another part, and what it says that is not known here."""
        self.folders = [*self.folders, *other.folders]
        if "symbol" in what and other.symbol:
            self.symbol = self.own_symbol = replace(other.symbol)
        if "footprint" in what and other.footprint:
            models = other.footprint.models or self.footprint.models
            self.footprint = self.own_footprint = replace(other.footprint, models=models)
            self.footprints = {**self.footprints, **other.footprints}
        elif "3D model" in what and other.footprint.models:
            self.footprint = replace(self.footprint, models=other.footprint.models)
            if not self.footprint.link:
                self.own_footprint = self.footprint
        for attribute in ("mpn", "manufacturer", "digikey_pn", "mouser_pn", "lcsc_pn", "value", "description", "package"):
            if not getattr(self.fields, attribute):
                setattr(self.fields, attribute, getattr(other.fields, attribute))
        if self.fields.datasheet in ("", "~"):
            self.fields.datasheet = other.fields.datasheet
        if other.symbol and "symbol" in what:
            self.fields.reference = other.fields.reference or self.fields.reference
        self.source = " + ".join(dict.fromkeys(filter(None, [self.source, other.source])))

    def place_model(self, offset: Sequence[float], rotate: Sequence[float]) -> None:
        """Move and turn the 3D model on the footprint, in mm and degrees."""
        if self.footprint.link and not self.copy_footprint:
            raise KiCadError("This footprint belongs to one of KiCad’s libraries. Copy it with the part to change it.")
        tree = parse(self.footprint.text)
        node = next((item for item in tree if isinstance(item, list) and item[:1] == ["model"]), None)
        if node is None:
            if not self.footprint.models:
                raise KiCadError("There is no 3D model to move.")
            node = ["model", self.footprint.models[0].name, ["scale", ["xyz", 1, 1, 1]]]
            tree.append(node)
        node[2:] = [
            ["offset", ["xyz", *map(float, offset)]],
            *([item for item in node[2:] if isinstance(item, list) and item[0] not in ("offset", "rotate")]),
            ["rotate", ["xyz", *map(float, rotate)]],
        ]
        self.footprint.text = serialize(tree, number_precision=6)

    # -------------------------------------------------------------- saving

    @property
    def linked_footprint(self) -> str:
        """The footprint in a library of KiCad that the symbol names, or ``""`` when the part brings its own."""
        return "" if self.copy_footprint else self.footprint.link

    @property
    def can_keep(self) -> bool:
        """Whether KiCad's libraries have all of it."""
        return bool(self.symbol.link) and (not self.footprint or bool(self.linked_footprint))

    def component(self) -> ImportedComponent:
        """Return the part as it is saved.  A footprint that is only linked stays in its library."""
        kept = replace(self.fields, extra={
            name: text for name, text in self.fields.extra.items() if name not in self.left_out and text
        })
        for key, (attribute, _) in KNOWN_FIELDS.items():
            name, text = self.names.get(key, key), getattr(kept, attribute)
            if name in self.left_out:
                setattr(kept, attribute, "")
            elif name != key and text:
                setattr(kept, attribute, "")
                kept.extra[name] = text
        kept.value = kept.value or self.fields.mpn or self.name
        linked = kept.footprint = self.linked_footprint
        with_text = bool(self.footprint) and not linked
        return ImportedComponent(
            name=self.name, fields=kept, symbol_sexpr=self.symbol.text,
            footprint_sexpr=self.footprint.text if with_text else "",
            model_paths=list(self.footprint.models) if with_text or not self.footprint else [],
        )


def fields_of(symbol: SymbolDef) -> Tuple[FieldSet, Dict[str, str]]:
    """Return the fields of a symbol in a library, and what those that KiAssist knows are called there."""
    said = {prop.key: prop.value for prop in symbol.properties if not prop.key.startswith("Sim.")}
    names: Dict[str, str] = {}
    for name in said:
        known = normalize_field_name(name)
        if known in KNOWN_FIELDS and (said[name] or known not in names):
            names[known] = name
    fields = normalize_fields(said)
    if not said.get(names.get("MPN", "")):
        fields.mpn = ""  # it was made from the value, which is a "10k" just as well
    fields.value = fields.value or symbol.name
    return fields, names
