"""KiCad symbol library (.kicad_sym) file model.

Provides :class:`SymbolLibrary`, :class:`SymbolDef`, :class:`SymbolUnit`,
and :class:`Pin` classes for reading, modifying, and writing KiCad symbol
library files.

Typical usage::

    lib = SymbolLibrary.load("Device.kicad_sym")
    sym = lib.find_by_name("R")
    print([p.number for p in sym.pins()])
    lib.save("Device.kicad_sym")
"""

from __future__ import annotations

import copy
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, List, Optional

from .models import Effects, Position, Property
from .sexpr import QStr, SExpr, parse, parse_lenient, serialize
from ._helpers import (
    _drop, _find, _find_all, _parse_position, _parse_property, _property_to_tree, _put, _replace_all,
)

#: The format KiCad 11 writes.
SYMBOL_FORMAT = 20261130
#: The format of new libraries, which KiCad 8 and later can read.
NEW_LIBRARY_FORMAT = 20231120


# ---------------------------------------------------------------------------
# Pin
# ---------------------------------------------------------------------------


@dataclass
class Pin:
    """A single pin in a symbol definition.

    Attributes:
        electrical_type: KiCad electrical type keyword (e.g. ``"input"``,
                         ``"output"``, ``"bidirectional"``, ``"power_in"``).
        graphic_style:   Graphic style keyword (e.g. ``"line"``, ``"inverted"``).
        position:        Pin's anchor position and angle.
        length:          Pin length in mm.
        name:            Pin name label.
        number:          Pin number string (e.g. ``"1"``, ``"A2"``).
    """

    electrical_type: str = "unspecified"
    graphic_style: str = "line"
    position: Position = field(default_factory=lambda: Position(0, 0))
    length: float = 2.54
    name: str = ""
    number: str = ""
    raw_tree: Optional[List[SExpr]] = field(default=None, repr=False, compare=False)

    @classmethod
    def from_tree(cls, tree: List[SExpr]) -> "Pin":
        p = cls(raw_tree=tree)
        if len(tree) > 1:
            p.electrical_type = str(tree[1])
        if len(tree) > 2:
            p.graphic_style = str(tree[2])
        at = _find(tree, "at")
        if at:
            p.position = _parse_position(at)
        length_node = _find(tree, "length")
        if length_node and len(length_node) > 1:
            p.length = float(length_node[1])
        name_node = _find(tree, "name")
        if name_node and len(name_node) > 1:
            p.name = str(name_node[1])
        number_node = _find(tree, "number")
        if number_node and len(number_node) > 1:
            p.number = str(number_node[1])
        return p

    def to_tree(self) -> List[SExpr]:
        if self.raw_tree is not None:
            tree, old = self.raw_tree, Pin.from_tree(self.raw_tree)
            tree[1:3] = [self.electrical_type, self.graphic_style]
            if self.position != old.position:
                _put(tree, "at", *self.position)
            if self.length != old.length:
                _put(tree, "length", self.length)
            for tag, text, before in (("name", self.name, old.name), ("number", self.number, old.number)):
                if text != before:
                    node = _find(tree, tag)
                    _put(tree, tag, QStr(text), *(node[2:] if node else ()))
            return tree
        return [
            "pin",
            self.electrical_type,
            self.graphic_style,
            ["at", self.position.x, self.position.y, self.position.angle],
            ["length", self.length],
            ["name", QStr(self.name), ["effects", ["font", ["size", 1.27, 1.27]]]],
            ["number", QStr(self.number), ["effects", ["font", ["size", 1.27, 1.27]]]],
        ]


# ---------------------------------------------------------------------------
# SymbolUnit
# ---------------------------------------------------------------------------


@dataclass
class SymbolUnit:
    """One unit of a (possibly multi-unit) symbol.

    Attributes:
        unit_number: Which unit this is (0 = common graphics, 1+ = unit variants).
        style:       Style index (0 = normal, 1 = DeMorgan alternate body).
        pins:        Pins belonging to this unit.
        raw_tree:    Original S-expression for graphics preservation.
    """

    unit_number: int = 0
    style: int = 0
    pins: List[Pin] = field(default_factory=list)
    raw_tree: Optional[List[SExpr]] = field(default=None, repr=False)

    @classmethod
    def from_tree(cls, tree: List[SExpr]) -> "SymbolUnit":
        unit = cls(raw_tree=tree)
        # Name is like "Device:R_0_1" — extract numbers from last two parts
        if len(tree) > 1:
            parts = str(tree[1]).split("_")
            try:
                unit.style = int(parts[-1])
                unit.unit_number = int(parts[-2])
            except (ValueError, IndexError):
                pass
        for pin_tree in _find_all(tree, "pin"):
            unit.pins.append(Pin.from_tree(pin_tree))
        return unit

    def to_tree(self, parent_name: str = "") -> List[SExpr]:
        if self.raw_tree is not None:
            # If the parent was renamed we must patch the unit name in the
            # preserved raw tree so KiCad sees the correct prefix.
            if parent_name and len(self.raw_tree) > 1:
                old_name = str(self.raw_tree[1])
                expected_suffix = f"_{self.unit_number}_{self.style}"
                new_name = f"{parent_name}{expected_suffix}"
                if old_name != new_name:
                    self.raw_tree[1] = QStr(new_name)
            _replace_all(self.raw_tree, {"pin"}, [pin.to_tree() for pin in self.pins])
            return self.raw_tree
        unit_name = f"{parent_name}_{self.unit_number}_{self.style}" if parent_name else f"unit_{self.unit_number}_{self.style}"
        tree: List[SExpr] = ["symbol", QStr(unit_name)]
        for pin in self.pins:
            tree.append(pin.to_tree())
        return tree


# ---------------------------------------------------------------------------
# SymbolDef
# ---------------------------------------------------------------------------


@dataclass
class SymbolDef:
    """A symbol definition inside a :class:`SymbolLibrary`.

    Attributes:
        name:               Symbol name string (e.g. ``"R"``, ``"NE555"``).
        extends:            Name of the parent symbol if this one extends it.
        pin_numbers_hide:   Whether pin numbers are hidden.
        pin_names_offset:   Offset for pin name labels.
        properties:         Key/value property list.
        units:              List of :class:`SymbolUnit` sub-symbols.
        raw_tree:           Original S-expression tree for round-trip fidelity.
    """

    name: str = ""
    extends: str = ""
    pin_numbers_hide: bool = False
    pin_names_offset: float = 1.016
    properties: List[Property] = field(default_factory=list)
    units: List[SymbolUnit] = field(default_factory=list)
    raw_tree: Optional[List[SExpr]] = field(default=None, repr=False)

    def pins(self) -> List[Pin]:
        """Return all pins across all units."""
        result: List[Pin] = []
        for unit in self.units:
            result.extend(unit.pins)
        return result

    def pin_text(self) -> str:
        """Return its pins in one line: ``1 VIN (power_in), 2/5 GND (power_in), 3 IO4``, by unit when it has several."""
        units: Dict[int, Dict[Tuple[str, str], List[str]]] = {}
        for unit in self.units:
            if unit.style > 1:  # the other way to draw it has the same pins
                continue
            for pin in unit.pins:
                units.setdefault(unit.unit_number, {}).setdefault((pin.name, pin.electrical_type), []).append(pin.number)

        def line(pins: Dict[Tuple[str, str], List[str]]) -> str:
            return ", ".join(
                "/".join(numbers) + (f" {name}" if name not in ("", "~") else "")
                + ("" if kind in ("passive", "bidirectional") else f" ({kind})")
                for (name, kind), numbers in pins.items()
            )

        if len(units) < 2:
            return "".join(map(line, units.values()))
        return "; ".join(f"unit {number}: {line(units[number])}" if number else line(units[0]) for number in sorted(units))

    @classmethod
    def from_tree(cls, tree: List[SExpr]) -> "SymbolDef":
        sd = cls(raw_tree=tree)
        sd.name = str(tree[1]) if len(tree) > 1 else ""
        extends_node = _find(tree, "extends")
        if extends_node and len(extends_node) > 1:
            sd.extends = str(extends_node[1])
        pin_numbers_node = _find(tree, "pin_numbers")
        if pin_numbers_node:
            sd.pin_numbers_hide = "hide" in pin_numbers_node or _find(pin_numbers_node, "hide") is not None
        pin_names_node = _find(tree, "pin_names")
        if pin_names_node:
            offset_node = _find(pin_names_node, "offset")
            if offset_node and len(offset_node) > 1:
                sd.pin_names_offset = float(offset_node[1])
        sd.properties = [_parse_property(node) for node in _find_all(tree, "property")]
        for unit_tree in _find_all(tree, "symbol"):
            sd.units.append(SymbolUnit.from_tree(unit_tree))
        return sd

    def to_tree(self) -> List[SExpr]:
        properties = [_property_to_tree(prop) for prop in self.properties]
        units = [unit.to_tree(parent_name=self.name) for unit in self.units]
        if self.raw_tree is not None:
            tree, old = self.raw_tree, SymbolDef.from_tree(self.raw_tree)
            if self.name != old.name:
                tree[1] = QStr(self.name)
            if self.extends != old.extends:
                _drop(tree, "extends")
                if self.extends:
                    tree.insert(2, ["extends", QStr(self.extends)])
            if self.pin_numbers_hide != old.pin_numbers_hide:
                _drop(tree, "pin_numbers")
                if self.pin_numbers_hide:
                    tree.insert(2, ["pin_numbers", ["hide", "yes"]])
            if self.pin_names_offset != old.pin_names_offset:
                if _find(tree, "pin_names") is None:
                    tree.insert(2, ["pin_names"])
                _put(_find(tree, "pin_names"), "offset", self.pin_names_offset)
            _replace_all(tree, {"property"}, properties)
            _replace_all(tree, {"symbol"}, units)
            return tree
        tree: List[SExpr] = ["symbol", QStr(self.name)]
        if self.extends:
            tree.append(["extends", QStr(self.extends)])
        if self.pin_numbers_hide:
            tree.append(["pin_numbers", ["hide", "yes"]])
        tree.append(["pin_names", ["offset", self.pin_names_offset]])
        return [*tree, *properties, *units]

    def set_property(self, key: str, value: str) -> None:
        """Change a property, or add it as hidden text."""
        for prop in self.properties:
            if prop.key == key and not prop.private:
                prop.value = value
                return
        shown = key in ("Reference", "Value")
        self.properties.append(Property(key, value, Position(0.0, 0.0), Effects(hide=not shown)))

    def add_pin(self, pin: Pin) -> None:
        """Add a pin to the first unit that has pins, or to a new one."""
        unit = next((unit for unit in self.units if unit.pins), None)
        if unit is None:
            unit = next((unit for unit in self.units if unit.unit_number), None)
        if unit is None:
            unit = SymbolUnit(unit_number=1, style=1)
            self.units.append(unit)
        unit.pins.append(pin)


# ---------------------------------------------------------------------------
# SymbolLibrary
# ---------------------------------------------------------------------------


def _cut_symbol(text: str, name: str) -> Optional[List[SExpr]]:
    """Return the symbol *name* from the text of a library, or ``None`` when it is not found in this way.

    KiCad begins and ends each symbol on a line of its own.  In a file that is
    written otherwise, the text up to such a line is not one whole expression.
    """
    start = re.search(rf"^(\t|  )\(symbol {re.escape(serialize(QStr(name)))}", text, re.MULTILINE)
    end = text.find(f"\n{start[1]})", start.end()) if start else -1
    if end < 0:
        return None
    try:
        return parse(text[start.start():end] + ")")
    except ValueError:
        return None


@dataclass
class SymbolLibrary:
    """Model for a KiCad symbol library file (.kicad_sym).

    Attributes:
        version:   File format version integer.
        generator: Name of the tool that last wrote the file.
        symbols:   All symbol definitions in the library.
    """

    version: int = 0
    generator: str = ""
    generator_version: str = ""
    symbols: List[SymbolDef] = field(default_factory=list)
    _extra: List[List[SExpr]] = field(default_factory=list, repr=False)

    # ------------------------------------------------------------------
    # Load / save
    # ------------------------------------------------------------------

    @classmethod
    def load(cls, path: str | os.PathLike) -> "SymbolLibrary":
        """Load a symbol library from *path*.

        Supports both single ``.kicad_sym`` files and KiCad 10+
        ``.kicad_symdir`` directories (which contain one ``.kicad_sym``
        file per symbol).

        Args:
            path: Path to a ``.kicad_sym`` file or ``.kicad_symdir``
                  directory.

        Returns:
            Parsed :class:`SymbolLibrary`.

        Raises:
            FileNotFoundError: If *path* does not exist.
            ValueError: If the file is not a valid KiCad symbol library.
        """
        p = Path(path)
        if p.is_dir():
            return cls._load_symdir(p)
        text = p.read_text(encoding="utf-8")
        try:
            tree = parse(text)
        except ValueError:
            # File may be structurally corrupt (e.g. extra close-parens
            # that cause the root expression to close prematurely).
            # Fall back to lenient parsing which merges fragments.
            import logging
            logging.getLogger(__name__).warning(
                "Strict parse failed for %s — retrying with lenient parser",
                path,
            )
            tree = parse_lenient(text)
        lib = cls._from_tree(tree)
        lib._reassemble_fragments()
        return lib

    @classmethod
    def load_only(cls, path: str | os.PathLike, *names: str) -> "SymbolLibrary":
        """Load the symbols *names* of a library, and those they are made from, to look at them.

        Some of KiCad's libraries have megabytes, and reading all of one takes
        a hundred times as long.  A name that is not there is left out.  Not
        for a library that will be saved: the others would be lost.

        Raises:
            FileNotFoundError, ValueError: As :meth:`load`.
        """
        p = Path(path)
        if p.is_dir():
            return cls.load(p)
        text, lib, wanted = p.read_text(encoding="utf-8"), cls(), list(dict.fromkeys(names))
        for name in wanted:
            tree = _cut_symbol(text, name)
            symbol = SymbolDef.from_tree(tree) if tree else None
            if symbol is None or not (symbol.extends or symbol.units):
                return cls.load(p)  # written in another way than KiCad does, or it is not there
            lib.symbols.append(symbol)
            if symbol.extends and symbol.extends not in wanted:
                wanted.append(symbol.extends)
        return lib

    @classmethod
    def _load_symdir(cls, dirpath: Path) -> "SymbolLibrary":
        """Load a KiCad 10+ directory-based symbol library.

        Each ``.kicad_sym`` file in *dirpath* contains one symbol.
        All are merged into a single :class:`SymbolLibrary`.
        """
        lib = cls()
        for sym_file in sorted(dirpath.glob("*.kicad_sym")):
            try:
                text = sym_file.read_text(encoding="utf-8")
                tree = parse(text)
                sub = cls._from_tree(tree)
                lib.symbols.extend(sub.symbols)
                if not lib.version and sub.version:
                    lib.version = sub.version
                    lib.generator = sub.generator
                    lib.generator_version = sub.generator_version
            except Exception:
                import logging
                logging.getLogger(__name__).debug(
                    "Failed to parse symbol file %s", sym_file, exc_info=True,
                )
                continue
        return lib

    def save(self, path: str | os.PathLike) -> None:
        """Write the symbol library to *path*.

        Args:
            path: Destination ``.kicad_sym`` file path.
        """
        Path(path).write_text(self.to_text(), encoding="utf-8")

    def to_text(self) -> str:
        """Return the library as KiCad's file has it."""
        return serialize(self._to_tree(), indent=0, number_precision=4) + "\n"

    # ------------------------------------------------------------------
    # CRUD helpers
    # ------------------------------------------------------------------

    def add_symbol(self, symbol: SymbolDef) -> None:
        """Add *symbol* to the library.

        Raises:
            ValueError: If a symbol with the same name already exists.
        """
        if self.find_by_name(symbol.name) is not None:
            raise ValueError(f"Symbol '{symbol.name}' already exists in the library")
        self.symbols.append(symbol)

    def remove_symbol(self, name: str) -> bool:
        """Remove the symbol named *name*.

        Returns:
            ``True`` if removed, ``False`` if not found.
        """
        for i, sym in enumerate(self.symbols):
            if sym.name == name:
                del self.symbols[i]
                return True
        return False

    def modify_symbol(self, name: str, **kwargs: Any) -> bool:
        """Update attributes of the symbol named *name*.

        Keyword arguments correspond to :class:`SymbolDef` attributes.  For
        its properties, see :meth:`SymbolDef.set_property`.

        Returns:
            ``True`` if the symbol was found and updated, ``False`` otherwise.
        """
        sym = self.find_by_name(name)
        if sym is None:
            return False
        for attr, val in kwargs.items():
            if attr not in SymbolDef.__dataclass_fields__:
                raise TypeError(f"A symbol has no attribute {attr!r}")
            setattr(sym, attr, val)
        return True

    def find_by_name(self, name: str) -> Optional[SymbolDef]:
        """Return the :class:`SymbolDef` with the given *name*, or ``None``."""
        for sym in self.symbols:
            if sym.name == name:
                return sym
        return None

    def standalone(self, name: str) -> Optional[SymbolDef]:
        """Return a copy of a symbol that needs no other one, or ``None`` if there is no *name*.

        KiCad's libraries keep a symbol like ``LM358`` as a few fields and the
        name of another symbol that it looks like.  Such a symbol has no pins
        of its own, and alone in another library KiCad refuses to load it.

        Raises:
            ValueError: The symbol it is made from is missing.
        """
        chain: List[SymbolDef] = []
        symbol = self.find_by_name(name)
        if symbol is None:
            return None
        while symbol not in chain:
            chain.append(symbol)
            if not symbol.extends:
                break
            parent = self.find_by_name(symbol.extends)
            if parent is None:
                raise ValueError(f"The symbol {name} is made from {symbol.extends}, which is not in the library.")
            symbol = parent
        else:
            raise ValueError(f"The symbol {name} is made from itself.")

        tree = copy.deepcopy(chain[-1]).to_tree()
        for derived in reversed(chain[:-1]):
            for node in copy.deepcopy(derived).to_tree()[2:]:
                if not isinstance(node, list) or not node or node[0] in ("extends", "symbol"):
                    continue
                if node[0] != "property":
                    _put(tree, node[0], *node[1:], at=None if _find(tree, node[0]) else 2)
                    continue
                key = _parse_property(node).key
                properties = _find_all(tree, "property")
                same = next((old for old in properties if _parse_property(old).key == key), None)
                if same is not None:
                    same[:] = node
                else:
                    _replace_all(tree, {"property"}, [*properties, node])
        found = SymbolDef.from_tree(tree)
        found.name = name
        return SymbolDef.from_tree(found.to_tree())

    def drawn(self, name: str) -> Optional[SymbolDef]:
        """Return the symbol that has the pins of *name*: itself, or the one that it is made from."""
        symbol, seen = self.find_by_name(name), set()
        while symbol and symbol.extends and symbol.name not in seen:
            seen.add(symbol.name)
            symbol = self.find_by_name(symbol.extends)
        return symbol

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @classmethod
    def _from_tree(cls, tree: List[SExpr]) -> "SymbolLibrary":
        if not tree or tree[0] != "kicad_symbol_lib":
            raise ValueError(
                "Not a valid KiCad symbol library file (expected 'kicad_symbol_lib' root tag)"
            )
        lib = cls()
        version_node = _find(tree, "version")
        if version_node and len(version_node) > 1:
            lib.version = int(version_node[1])
        gen_node = _find(tree, "generator")
        if gen_node and len(gen_node) > 1:
            lib.generator = str(gen_node[1])
        gen_ver_node = _find(tree, "generator_version")
        if gen_ver_node and len(gen_ver_node) > 1:
            lib.generator_version = str(gen_ver_node[1])
        known = {"version", "generator", "generator_version", "symbol"}
        for node in tree[1:]:
            if isinstance(node, list) and node and node[0] == "symbol":
                lib.symbols.append(SymbolDef.from_tree(node))
            elif isinstance(node, list) and node and node[0] not in known:
                lib._extra.append(node)
        return lib

    def _to_tree(self) -> List[SExpr]:
        tree: List[SExpr] = ["kicad_symbol_lib"]
        tree.append(["version", self.version])
        tree.append(["generator", QStr(self.generator)])
        if self.generator_version:
            tree.append(["generator_version", QStr(self.generator_version)])
        for sym in self.symbols:
            tree.append(sym.to_tree())
        return tree + self._extra

    def _reassemble_fragments(self) -> None:
        """Re-attach orphaned sub-symbol units to their parent symbols.

        After lenient parsing of a corrupted file, sub-symbols like
        ``EVQ-Q2S03W_0_1`` may appear as top-level symbols instead of
        being children of ``EVQ-Q2S03W``.  This method detects orphaned
        units (names matching ``<parent>_<int>_<int>``) and moves them
        back inside their parent as :class:`SymbolUnit` entries.
        """
        _UNIT_SUFFIX = re.compile(r'^(.+)_(\d+)_(\d+)$')

        # Build a lookup of parent symbols by name
        parent_map: dict[str, SymbolDef] = {}
        for sym in self.symbols:
            if not _UNIT_SUFFIX.match(sym.name):
                parent_map[sym.name] = sym

        orphans_to_remove: list[str] = []

        for sym in self.symbols:
            m = _UNIT_SUFFIX.match(sym.name)
            if not m:
                continue
            parent_name = m.group(1)
            parent = parent_map.get(parent_name)
            if parent is None:
                continue
            # Check if parent already has this unit
            already_has = any(
                u.unit_number == int(m.group(2)) and u.style == int(m.group(3))
                for u in parent.units
            )
            if already_has:
                continue
            # Convert orphaned symbol into a SymbolUnit and attach
            unit = SymbolUnit.from_tree(sym.raw_tree) if sym.raw_tree else SymbolUnit()
            unit.unit_number = int(m.group(2))
            unit.style = int(m.group(3))
            parent.units.append(unit)
            orphans_to_remove.append(sym.name)

        if orphans_to_remove:
            self.symbols = [
                s for s in self.symbols if s.name not in set(orphans_to_remove)
            ]
