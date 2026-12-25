"""What goes wrong in KiCad with the parts of a library, and how they are repaired.

:class:`~kiassist_utils.kicad_parser.analyzer.LibraryAnalyzer` finds and fixes
things in the files.  Here its findings become sentences about parts, together
with what only shows between the files: a footprint that KiCad does not find,
or one without a pad for a pin.  A repair is worked out in memory first, so
that it can be shown, and the files are copied before they are changed.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Collection, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from ..config_store import kiassist_home
from ..importer.pin_pads import PinPadCheck, check_pins_and_pads
from ..kicad_parser.analyzer import Issue, LibraryAnalyzer, StructuralValidationError
from ..kicad_parser.footprint import Footprint
from ..kicad_parser.library import LibraryDiscovery, find_model
from ..kicad_parser.sexpr import parse, serialize
from ..kicad_parser.symbol_lib import SymbolDef, SymbolLibrary
from .circuit import reference_key
from .libraries import kicad_loads
from .session import KiCadError

__all__ = ["Health", "OwnLibrary", "Repair", "check", "last_copy", "plan_repair", "put_back"]

logger = logging.getLogger(__name__)

#: Copies of a library that are kept.
_COPIES = 10
#: Lines of one part that a repair shows.
_SHOWN_LINES = 60

# ------------------------------------------------------------------- words

#: What some pins or pads of a part have: for one, for many, and what it leads to.
_ABOUT_PINS = {
    "fix_pin_type": ("has an electrical type that KiCad does not know", "have electrical types that KiCad does not know", "KiCad cannot load the library because of it."),
    "fix_pin_style": ("has a shape that KiCad does not know", "have shapes that KiCad does not know", "KiCad cannot load the library because of it."),
    "remove_pin_uuid": ("has a UUID", "have UUIDs", "KiCad cannot load the library because of it. An earlier version of KiAssist wrote them."),
    "duplicate_pin": ("is there more than once", "are there more than once", ""),
    "pad_type": ("is of a type that KiCad does not know", "are of a type that KiCad does not know", "KiCad cannot load the footprint because of it."),
    "pad_shape": ("has a shape that KiCad does not know", "have shapes that KiCad does not know", "KiCad cannot load the footprint because of it."),
    "pad_size": ("has no size", "have no size", ""),
    "fix_pad_layers": ("is on no layer", "are on no layer", "There is no copper to solder to."),
    "unknown_layer": ("is on a layer that KiCad does not have", "are on layers that KiCad does not have", ""),
    "no_drill": ("goes through the board, but has no hole", "go through the board, but have no hole", ""),
    "remove_smd_drill": ("is on the surface, but has a hole", "are on the surface, but have holes", ""),
}
#: The same for the part itself.
_ABOUT_PART = {
    "no_name": ("One of the parts has no name.", ""),
    "duplicate_symbol": ("{it} is in the library {count} times.", "KiCad shows only one of them."),
    "sanitize_name": ("The name {it} has characters that KiCad does not allow.", ""),
    "sanitize_fp_name": ("The name {it} has characters that KiCad does not allow.", ""),
    "set_default_reference": ("{it} has no reference letter.", "KiCad cannot number it, as U1 or J1 for example."),
    "deduplicate_properties": ("{it} has the field {property} more than once.", "KiCad keeps one of them."),
    "unit_name": ("A unit of {it} does not carry its name.", "KiCad cannot load the library because of it."),
    "no_units": ("{it} has no pins and no drawing.", ""),
    "overlapping_pads": ("Pads {pad_a} and {pad_b} of {it} are in the same place.", ""),
}
#: What does not change how a part works.
_SMALL = {
    "too_new": "Written by a newer version of KiCad than 11, so some of this may be wrong",
    "set_version": "Does not say in which format it is written",
    "set_generator": "Does not say which program wrote it",
    "add_property": "Without a field that every symbol has",
    **dict.fromkeys(
        ("remove_property_ids", "fix_bare_hide", "add_exclude_from_sim", "add_in_bom", "add_on_board"),
        "Written the way that older versions of KiCad did",
    ),
    "zero_length": "Pins without a length",
    "no_description": "No description",
    "no_tags": "No search words",
    "regenerate_pad_uuid": "Pads with the same ID",
    "unusual_layer": "Not on the front or the back of the board",
    "no_pads": "No pads",
    "no_courtyard": "No courtyard, so DRC does not say when other parts are too close",
    "no_fab": "No outline for the drawing of the board",
    "no_model": "No 3D model",
    "no_reference_text": "No text for the reference",
    "no_value_text": "No text for the value",
    "set_smd_attr": "Does not say that it is soldered on the surface",
    "set_thru_attr": "Does not say that it has leads through the board",
}
#: Kinds of parts whose datasheet somebody wants to read.
_WITH_DATASHEET = {"U", "IC", "Q", "MOD", "PS", "VR"}


def _names(numbers: Sequence[str]) -> str:
    shown = sorted(dict.fromkeys(numbers), key=reference_key)
    return ", ".join(shown) if len(shown) <= 8 else f"{', '.join(shown[:8])} and {len(shown) - 8} more"


# --------------------------------------------------------------- a library


@dataclass(frozen=True)
class OwnLibrary:
    """Symbols and footprints that KiCad lists under the same name."""

    name: str
    symbols: Optional[Path] = None
    footprints: Optional[Path] = None

    def symbol_files(self) -> List[Path]:
        if self.symbols is None:
            return []
        return sorted(self.symbols.glob("*.kicad_sym")) if self.symbols.is_dir() else [self.symbols]

    def footprint_files(self) -> List[Path]:
        return sorted(self.footprints.glob("*.kicad_mod")) if self.footprints and self.footprints.is_dir() else []


@dataclass
class Problem:
    """Something about a part that goes wrong in KiCad."""

    #: ``symbol:NAME``, ``footprint:NAME`` or ``file:NAME``.
    key: str
    message: str
    why: str = ""
    can_repair: bool = False

    def to_dict(self) -> Dict[str, Any]:
        kind, _, part = self.key.partition(":")
        return {"key": self.key, "kind": kind, "part": part, "message": self.message, "why": self.why, "repair": self.can_repair}


@dataclass
class Health:
    """What there is to say about a library."""

    library: OwnLibrary
    symbols: int = 0
    footprints: int = 0
    models: int = 0
    problems: List[Problem] = field(default_factory=list)
    #: The parts with each of the small things.
    small: "OrderedDict[str, List[str]]" = field(default_factory=OrderedDict)
    #: Parts with small things that a repair takes care of.
    small_repairs: List[str] = field(default_factory=list)
    no_datasheet: List[str] = field(default_factory=list)
    #: The name of each part, and what it is.
    parts: List[Tuple[str, str]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.library.name, "symbols": self.symbols, "footprints": self.footprints, "models": self.models,
            "problems": [problem.to_dict() for problem in self.problems],
            "small": [{"what": what, "parts": parts} for what, parts in self.small.items()],
            "small_repairs": self.small_repairs, "no_datasheet": self.no_datasheet,
            "parts": [{"name": name, "description": description} for name, description in self.parts],
        }


def _sort_out(key: str, issues: Iterable[Issue], health: Health) -> None:
    """Turn what the analyzer found about one part into problems and small things."""
    kind, _, name = key.partition(":")
    of_kind: "OrderedDict[str, List[Issue]]" = OrderedDict()
    for issue in issues:
        of_kind.setdefault(issue.kind, []).append(issue)
    for what, found in of_kind.items():
        fixable = any(issue.fixable for issue in found) or what == "unit_name"
        if what in _SMALL:
            parts = health.small.setdefault(_SMALL[what], [])
            if name not in parts:
                parts.append(name)
            if fixable and key not in health.small_repairs:
                health.small_repairs.append(key)
        elif what in _ABOUT_PINS:
            one, many, why = _ABOUT_PINS[what]
            noun = "pin" if kind == "symbol" else "pad"
            numbers = list(dict.fromkeys(str(issue.details.get(noun, "")) for issue in found))
            text = f"{noun.capitalize()} {numbers[0]} of {name} {one}." if len(numbers) == 1 else f"{noun.capitalize()}s {_names(numbers)} of {name} {many}."
            health.problems.append(Problem(key, text, why, fixable))
        elif what == "lost_model":
            for issue in found:
                model, there = issue.details["model"], issue.details["there"]
                health.problems.append(Problem(
                    key, f"KiCad does not find the 3D model of {name}.",
                    f"The footprint names {model}. " + (f"The file is in the library, as {there}." if there else "There is no such file in the library either."),
                    issue.fixable,
                ))
        elif what in _ABOUT_PART:
            for issue in found:
                text, why = _ABOUT_PART[what]
                health.problems.append(Problem(key, text.format(it=name, **issue.details), why, fixable))
        elif what:
            logger.debug("Not shown about %s: %s", name, found[0].message)  # what is normal, such as pads that share a number
        else:
            health.problems.append(Problem(key, f"{name} cannot be read.", found[0].message))


class _Footprints:
    """The footprints that symbols name, read once each."""

    def __init__(self, library: OwnLibrary, project_dir: Optional[str]) -> None:
        self._own, self._discovery = library, LibraryDiscovery(project_dir)
        self._text: Dict[str, Optional[str]] = {}

    def text(self, link: str) -> Optional[str]:
        """Return the footprint that KiCad finds for *link*, or ``None``."""
        if link not in self._text:
            library, _, name = link.partition(":")
            folder = self._discovery.resolve_footprint_library(library) if name else None
            try:
                self._text[link] = (folder / f"{name}.kicad_mod").read_text(encoding="utf-8") if folder else None
            except OSError:
                self._text[link] = None
        return self._text[link]

    def meant(self, link: str) -> str:
        """Return the footprint of the library that a symbol means with *link*, which KiCad does not find."""
        name = link.rpartition(":")[2]
        there = self._own.footprints and (self._own.footprints / f"{name}.kicad_mod").is_file()
        return f"{self._own.name}:{name}" if name and there else ""


def _field(symbol: SymbolDef, name: str) -> str:
    return next((prop.value.strip() for prop in symbol.properties if prop.key == name), "")


def _is_part(symbol: SymbolDef) -> bool:
    """Say if this is a part, and no power symbol or drawing."""
    return not any(isinstance(node, list) and node[:1] == ["power"] for node in symbol.raw_tree or ()) and not _field(symbol, "Reference").startswith("#")


def _check_links(library: SymbolLibrary, footprints: _Footprints, health: Health) -> None:
    """Compare the symbols with the footprints they name."""
    for symbol in filter(_is_part, library.symbols):
        key, link = f"symbol:{symbol.name}", _field(symbol, "Footprint")
        prefix = re.match(r"[A-Za-z]*", _field(symbol, "Reference"))
        if prefix and prefix[0].upper() in _WITH_DATASHEET and _field(symbol, "Datasheet") in ("", "~"):
            health.no_datasheet.append(symbol.name)
        if not link:
            continue
        text = footprints.text(link)
        if text is None:
            meant = footprints.meant(link)
            health.problems.append(Problem(
                key, f"KiCad does not find the footprint of {symbol.name}.",
                f"The symbol names {link}. " + (f"The library has it as {meant}." if meant else "None of KiCad’s libraries has it."), bool(meant),
            ))
            continue
        try:
            whole = library.standalone(symbol.name) or symbol
            compared: Optional[PinPadCheck] = check_pins_and_pads(serialize(whole.to_tree()), text)
        except ValueError:
            continue
        if compared and compared.pins_without_pad:
            many = len(compared.pins_without_pad) > 1
            health.problems.append(Problem(
                key, f"The footprint of {symbol.name} has no pad for pin{'s' if many else ''} {_names(compared.pins_without_pad)}.",
                f"{'They stay' if many else 'It stays'} unconnected on the board. The footprint is {link}.",
            ))


def check(library: OwnLibrary, project_dir: Optional[str] = None, *, ask_kicad: bool = True) -> Health:
    """Look for everything about a library that goes wrong in KiCad.

    Args:
        library:     The library.
        project_dir: The open project, whose libraries KiCad lists as well.
        ask_kicad:   Also let KiCad load it, when KiCad is on this computer.
    """
    analyzer, health = LibraryAnalyzer(project_dir), Health(library)
    footprints = _Footprints(library, project_dir)
    for file in library.symbol_files():
        report = analyzer.analyze_symbol_library(file)
        broken = [issue for issue in report.issues if issue.kind == "fix_stray_parens" or not issue.kind]
        if broken:
            fixable = any(issue.fixable for issue in broken)
            health.problems.append(Problem(
                f"file:{file.name}", f"KiCad cannot read {file.name}.",
                "It has a bracket too many, or one is missing." if fixable else broken[0].message, fixable,
            ))
            continue
        of_part: "OrderedDict[str, List[Issue]]" = OrderedDict()
        for issue in report.issues:
            of_part.setdefault(f"file:{file.name}" if issue.entity == "<library>" else f"symbol:{issue.entity}", []).append(issue)
        for key, issues in of_part.items():
            _sort_out(key, issues, health)
        found = SymbolLibrary.load(file)
        health.symbols += len(found.symbols)
        health.parts += [(symbol.name, _field(symbol, "Description").strip("~")) for symbol in filter(_is_part, found.symbols)]
        _check_links(found, footprints, health)
    models = set()
    for file in library.footprint_files():
        health.footprints += 1
        report = analyzer.analyze_footprint(file)
        if any(not issue.kind for issue in report.issues):
            health.problems.append(Problem(
                f"footprint:{file.stem}", f"KiCad cannot read the footprint {file.stem}.", "The file is damaged.", _can_mend(analyzer, file),
            ))
            continue
        _sort_out(f"footprint:{file.stem}", report.issues, health)
        named = (str(model[1]) for model in Footprint.load(file).models if len(model) > 1)
        models.update(there for name in named if (there := find_model(name, file.parent, project_dir)))
    health.models = len(models)
    if ask_kicad:
        blamed = any("KiCad cannot" in f"{problem.message} {problem.why}" for problem in health.problems)
        for path, there in ((library.symbols, library.symbol_files()), (library.footprints, library.footprint_files())):
            if path and there and not blamed and kicad_loads(path) is False:
                health.problems.insert(0, Problem(f"file:{path.name}", f"KiCad cannot load {path.name}.", "KiAssist did not find out why."))
    # What can be repaired comes first, and nothing is said twice.
    health.problems = list({(problem.key, problem.message): problem for problem in sorted(health.problems, key=lambda one: not one.can_repair)}.values())
    return health


def _can_mend(analyzer: LibraryAnalyzer, file: Path) -> bool:
    try:
        return analyzer.fix_footprint(file, dry_run=True) > 0
    except (StructuralValidationError, ValueError, OSError):
        return False


# ----------------------------------------------------------------- repairs


@dataclass
class _NewFile:
    path: Path
    old: str
    new: str


@dataclass
class Repair:
    """A repair that was worked out and not made yet."""

    library: OwnLibrary
    files: List[_NewFile] = field(default_factory=list)
    #: The lines of each part that change, each with ``-``, ``+`` or a space before it.
    changes: "OrderedDict[str, List[str]]" = field(default_factory=OrderedDict)
    notes: List[str] = field(default_factory=list)

    @property
    def id(self) -> str:
        return hashlib.sha256("".join(f"{file.path}\0{file.old}\0{file.new}\0" for file in self.files).encode()).hexdigest()[:12]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id, "library": self.library.name, "notes": self.notes, "changes": [
                {
                    "key": key, "part": key.partition(":")[2], "lines": lines[:_SHOWN_LINES], "more": max(0, len(lines) - _SHOWN_LINES),
                }
                for key, lines in self.changes.items()
            ],
        }

    def make(self) -> Path:
        """Copy the files, change them, and return the folder with the copies.

        Raises:
            KiCadError: Somebody changed one of them in the meantime, or it cannot be written.
        """
        for file in self.files:
            if _read(file.path) != file.old:
                raise KiCadError(f"{file.path.name} was changed in the meantime. Look at the repair again.")
        folder = _copies(self.library) / datetime.now().strftime("%Y-%m-%d %H-%M-%S.%f")
        folder.mkdir(parents=True)
        listed = []
        for number, file in enumerate(self.files):
            copy = f"{number:03} {file.path.name}"
            shutil.copy2(file.path, folder / copy)
            listed.append({"copy": copy, "path": str(file.path), "after": _digest(file.new)})
        (folder / "files.json").write_text(json.dumps(listed, indent=1), encoding="utf-8")
        for file in self.files:
            _write(file.path, file.new)
        for old in sorted(folder.parent.iterdir())[:-_COPIES]:
            shutil.rmtree(old, ignore_errors=True)
        return folder


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise KiCadError(f"{path.name} cannot be read: {exc}") from exc


def _write(path: Path, text: str) -> None:
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False) as file:
            file.write(text)
        shutil.copymode(path, file.name)
        os.replace(file.name, path)
    except OSError as exc:
        raise KiCadError(f"{path.name} cannot be written: {exc}") from exc


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _difference(before: str, after: str) -> List[str]:
    lines = difflib.unified_diff(before.expandtabs(2).splitlines(), after.expandtabs(2).splitlines(), n=1, lineterm="")
    return [line for line in lines if not line.startswith(("---", "+++", "@@"))]


def plan_repair(library: OwnLibrary, parts: Optional[Collection[str]] = None, project_dir: Optional[str] = None) -> Repair:
    """Work out the repair of some parts, or of the whole library, without changing it.

    Args:
        parts: As in :attr:`Problem.key`; all when it is ``None``.

    Raises:
        KiCadError: There is nothing that KiAssist can repair, or KiCad cannot
            load the result although it can load the library now.
    """
    analyzer, repair = LibraryAnalyzer(project_dir), Repair(library)
    footprints = _Footprints(library, project_dir)
    laid_out = True
    for file in library.symbol_files():
        names = None if parts is None or f"file:{file.name}" in parts else [key.partition(":")[2] for key in parts if key.startswith("symbol:")]
        if names == []:
            continue
        old = _read(file)
        try:
            nodes = [node for node in parse(old)[1:] if isinstance(node, list) and node[:1] == ["symbol"]]
            found = SymbolLibrary.load(file)
        except ValueError:
            if names is None:
                _mend(analyzer, file, old, f"file:{file.name}", repair)
            continue
        before = [serialize(node, number_precision=4) for node in nodes]
        analyzer._apply_symbol_fixes(found, names)
        for symbol in found.symbols:
            if (names is None or symbol.name in names) and _is_part(symbol) and (link := _field(symbol, "Footprint")):
                if footprints.text(link) is None and (meant := footprints.meant(link)):
                    symbol.set_property("Footprint", meant)
        new = found.to_text()
        after = [serialize(node, number_precision=4) for node in parse(new)[1:] if isinstance(node, list) and node[:1] == ["symbol"]]
        changed = {
            f"symbol:{node[1]}": _difference(one, other) for node, one, other in zip(nodes, before, after) if one != other
        }
        whole = serialize(parse(old), indent=0, number_precision=4) + "\n"
        if not changed and whole != new:
            changed[f"file:{file.name}"] = _difference(whole, new)
        if changed:
            repair.changes.update(changed)
            repair.files.append(_NewFile(file, old, new))
            laid_out &= whole == old
            renamed = [str(node[1]) for node, symbol in zip(nodes, found.symbols) if str(node[1]) != symbol.name]
            if renamed:
                repair.notes.append(f"{_names(renamed)} gets another name. Schematics that use it have to be pointed to the new one.")
    for file in library.footprint_files():
        key = f"footprint:{file.stem}"
        if parts is not None and key not in parts:
            continue
        old = _read(file)
        try:
            footprint = Footprint.load(file)
            before = serialize(parse(old), number_precision=6)
        except ValueError:
            _mend(analyzer, file, old, key, repair)
            continue
        if not analyzer.repair_footprint(footprint, file.parent):
            continue
        new = serialize(footprint._to_tree(), number_precision=6)
        repair.changes[key] = _difference(before, new)
        repair.files.append(_NewFile(file, old, new + "\n"))
        laid_out &= before.strip() == old.strip()
    if not repair.files:
        raise KiCadError("There is nothing here that KiAssist can repair.")
    if not laid_out:
        repair.notes.append("The rest of the file stays the same, but its lines are arranged the way KiCad does it.")
    _try(repair)
    return repair


def _mend(analyzer: LibraryAnalyzer, file: Path, old: str, key: str, repair: Repair) -> None:
    """Add the repair of a file that cannot even be read."""
    fix = analyzer.fix_symbol_library if file.suffix == ".kicad_sym" else analyzer.fix_footprint
    with tempfile.TemporaryDirectory(prefix="kiassist-repair-", ignore_cleanup_errors=True) as folder:
        copy = Path(folder) / file.name
        shutil.copyfile(file, copy)
        try:
            fix(copy)
        except (StructuralValidationError, ValueError) as exc:
            raise KiCadError(f"{file.name} is too damaged to be repaired: {exc}") from exc
        new = _read(copy)
    repair.changes[key] = _difference(old, new)
    repair.files.append(_NewFile(file, old, new))


def _try(repair: Repair) -> None:
    """Let KiCad load the repaired files."""
    with tempfile.TemporaryDirectory(prefix="kiassist-repair-", ignore_cleanup_errors=True) as folder:
        footprints = Path(folder) / "new.pretty"
        footprints.mkdir()
        tried: List[Tuple[Path, List[Path]]] = []
        for number, file in enumerate(repair.files):
            if file.path.suffix == ".kicad_mod":
                copy = footprints / file.path.name
            else:
                copy = Path(folder) / f"{number}.kicad_sym"
                tried.append((copy, [file.path]))
            copy.write_text(file.new, encoding="utf-8")
        if any(footprints.iterdir()):
            tried.append((footprints, [file.path for file in repair.files if file.path.suffix == ".kicad_mod"]))
        for copy, originals in tried:
            if kicad_loads(copy) is not False:
                continue
            if all(kicad_loads(original) for original in originals):
                raise KiCadError("KiCad cannot load the result of this repair, so nothing was changed.")
            repair.notes.append("KiCad cannot load it after this repair either, since there is more wrong with it.")


# ------------------------------------------------------------------ copies


def _copies(library: OwnLibrary) -> Path:
    """Return the folder with the copies of a library, which another one of the same name does not share."""
    name = re.sub(r"[^\w.-]", "_", library.name)
    return kiassist_home() / "library-copies" / f"{name}-{_digest(f'{library.symbols}|{library.footprints}')[:8]}"


def _newest(library: OwnLibrary) -> Iterator[Tuple[Path, List[Dict[str, str]]]]:
    folder = _copies(library)
    for copy in sorted(folder.iterdir(), reverse=True) if folder.is_dir() else ():
        try:
            yield copy, json.loads((copy / "files.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        return


def last_copy(library: OwnLibrary) -> Optional[Path]:
    """Return the copy from before the last repair, if the library is still as that repair left it."""
    for copy, files in _newest(library):
        try:
            if all(_digest(Path(file["path"]).read_text(encoding="utf-8")) == file["after"] for file in files):
                return copy
        except (OSError, UnicodeDecodeError):
            return None
    return None


def put_back(library: OwnLibrary) -> int:
    """Undo the last repair, and return how many files that were.

    Raises:
        KiCadError: The library was changed after it, or never repaired.
    """
    folder = last_copy(library)
    if folder is None:
        raise KiCadError("The library was changed after the repair, so it is not put back.")
    files = json.loads((folder / "files.json").read_text(encoding="utf-8"))
    for file in files:
        _write(Path(file["path"]), (folder / file["copy"]).read_text(encoding="utf-8"))
    shutil.rmtree(folder, ignore_errors=True)
    return len(files)
