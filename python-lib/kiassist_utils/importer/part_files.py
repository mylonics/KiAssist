"""Reads parts from the files that makers and CAD sites offer.

These are ZIP archives, and single symbols, footprints and 3D models.  Each
file is a part of its own.  Loose files of the same name belong together, and
so does what one archive has, unless that has several symbols: then each of
them is a part.  Nothing else is put together without the user, because the
symbol of one part with the footprint of another gives a wrong board.
"""

from __future__ import annotations

import logging
import re
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Dict, List, Optional, Sequence, Tuple

from ..kicad.cli import find_kicad_cli, run_kicad_cli
from ..kicad.session import KiCadError
from ..kicad_parser.footprint import bare_footprint
from ..kicad_parser.sexpr import parse, serialize
from ..kicad_parser.symbol_lib import SymbolDef, SymbolLibrary
from .field_normalizer import normalize_fields
from .format_upgrade import upgrade_footprint, upgrade_symbol_lib
from .models import FieldSet, ImportedComponent, ImportMethod
from .pin_pads import check_pins_and_pads

logger = logging.getLogger(__name__)

_SYMBOLS = (".kicad_sym", ".lib")
_FOOTPRINTS = (".kicad_mod", ".mod")
_MODELS = (".step", ".stp", ".wrl")
#: What can be opened.
FILE_TYPES = (".zip", *_SYMBOLS, *_FOOTPRINTS, *_MODELS)

#: More than any part needs, so that a damaged archive does not fill the disk.
_LARGEST_ARCHIVE = 1_000_000_000
#: A whole library has more, and nobody picks from a list that long.
_MOST_PARTS = 200


@dataclass
class FilePart:
    """A part that was in a file."""

    part: ImportedComponent
    warnings: List[str] = field(default_factory=list)
    #: All footprints that came with it, by name.
    footprints: Dict[str, str] = field(default_factory=dict)


def read_files(files: Sequence[Path], folder: Path) -> Tuple[List[FilePart], List[str]]:
    """Read every part in *files*, and say what could not be read.

    Args:
        folder: For what is unpacked and converted.  The 3D models stay there.
    """
    problems: List[str] = []
    groups: Dict[str, List[Path]] = {}
    for file in files:
        suffix = file.suffix.lower()
        if not file.is_file():
            problems.append(f"{file.name} is not there any more.")
        elif suffix not in FILE_TYPES:
            problems.append(f"{file.name} is no ZIP file, symbol, footprint or 3D model.")
        else:
            groups.setdefault(str(file) if suffix == ".zip" else _plain(file.stem), []).append(file)

    parts: List[FilePart] = []
    for group in groups.values():
        source = ", ".join(file.name for file in group)
        own = folder / uuid.uuid4().hex[:8]
        own.mkdir(parents=True)
        try:
            if group[0].suffix.lower() == ".zip":
                found = _parts_in(_unpack(group[0], own), group[0].stem, source, own)
                if not found:
                    problems.append(f"{source} has no symbol and no footprint for KiCad.")
            else:
                found = _parts_in(group, group[0].stem, source, own)
                if not found:
                    problems.append(f"{source} has nothing in it.")
        except (KiCadError, OSError, ValueError, zipfile.BadZipFile) as exc:
            logger.info("Could not read %s", source, exc_info=True)
            problems.append(f"{source} could not be read: {exc}")
            continue
        parts += found
    if len(parts) > _MOST_PARTS:
        problems.append(f"There are {len(parts)} parts in these files. These are the first {_MOST_PARTS}.")
    return parts[:_MOST_PARTS], problems


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower()) or name


def _unpack(archive: Path, folder: Path) -> List[Path]:
    with zipfile.ZipFile(archive) as opened:
        entries = [entry for entry in opened.infolist() if not entry.is_dir()]
        if sum(entry.file_size for entry in entries) > _LARGEST_ARCHIVE:
            raise KiCadError("it is too large for a part.")
        for entry in entries:
            if not (folder / entry.filename).resolve().is_relative_to(folder.resolve()):
                raise KiCadError(f"it wants to write outside of its folder ({entry.filename}).")
        opened.extractall(folder, entries)
    return sorted(
        file for file in folder.rglob("*")
        if file.is_file() and "__MACOSX" not in file.parts and not file.name.startswith(".")
    )


def _converted(file: Path, folder: Path) -> Path:
    """Have KiCad convert a library of KiCad 5 or earlier, and return the new one."""
    cli = find_kicad_cli()
    if cli is None:
        raise KiCadError(f"{file.name} is from KiCad 5 or earlier. Only KiCad can convert it, and it was not found here.")
    kind, target = ("sym", ".kicad_sym") if file.suffix.lower() == ".lib" else ("fp", ".pretty")
    made = folder / f"converted-{uuid.uuid4().hex[:8]}{target}"
    _, _, errors = run_kicad_cli(cli.path, [kind, "upgrade", "--output", str(made), str(file)], timeout=60)
    if not made.exists():
        raise KiCadError(f"KiCad could not convert {file.name}. {errors.strip()}".strip())
    return made


def _symbols_in(file: Path, folder: Path) -> Dict[str, SymbolDef]:
    if file.suffix.lower() == ".lib":
        file = _converted(file, folder)
    else:
        text = file.read_text(encoding="utf-8", errors="replace")
        newer = upgrade_symbol_lib(text)
        if newer != text:
            file = folder / f"{uuid.uuid4().hex[:8]}.kicad_sym"
            file.write_text(newer, encoding="utf-8")
    library = SymbolLibrary.load(file)
    # Some symbols are only a name and fields for another one.
    return {symbol.name: symbol for name in library.symbols if (symbol := library.standalone(name.name))}


def _footprints_in(file: Path, folder: Path) -> Dict[str, str]:
    files = [file]
    if file.suffix.lower() == ".mod" and not file.read_text(encoding="utf-8", errors="replace").lstrip().startswith("("):
        files = sorted(_converted(file, folder).glob("*.kicad_mod"))
    found = {}
    for one in files:
        text = upgrade_footprint(one.read_text(encoding="utf-8", errors="replace"))
        tree = parse(bare_footprint(text))
        if tree and tree[0] == "footprint":
            found[str(tree[1]).rpartition(":")[2] or one.stem] = serialize(tree, number_precision=6)
    return found


def _parts_in(files: Sequence[Path], name: str, source: str, folder: Path) -> List[FilePart]:
    def those(suffixes: Tuple[str, ...]) -> List[Path]:
        """Return the files of a kind.  Old ones are often there twice, and are then left out."""
        newer, older = ([file for file in files if file.suffix.lower() == suffix] for suffix in suffixes)
        return newer or older

    warnings: List[str] = []
    symbols: Dict[str, SymbolDef] = {}
    footprints: Dict[str, str] = {}
    for file in those(_SYMBOLS):
        symbols = {**_symbols_in(file, folder), **symbols}
    for file in those(_FOOTPRINTS):
        footprints = {**_footprints_in(file, folder), **footprints}
    models = [file for file in files if file.suffix.lower() in _MODELS]
    if not symbols and not footprints and (not models or source.lower().endswith(".zip")):
        return []

    details = _details([file for file in files if file.suffix.lower() in (".txt", ".csv")])
    parts = []
    for symbol in list(symbols.values()) or [None]:
        fields = _fields(symbol, details if len(symbols) < 2 else {})
        own_name = (symbol.name if symbol and len(symbols) > 1 else fields.mpn) or (
            symbol.name if symbol else next(iter(footprints), name)
        )
        footprint = _footprint_for(symbol, fields.footprint, footprints, len(symbols) < 2)
        part = ImportedComponent(
            name=own_name, fields=fields, symbol_sexpr=serialize(symbol.to_tree()) if symbol else "",
            footprint_sexpr=footprints.get(footprint, ""), import_method=ImportMethod.ZIP, source_info=source,
        )
        part.model_paths = _models_for([footprint, own_name], part.footprint_sexpr, models, len(symbols) < 2)
        fields.footprint = footprint or fields.footprint
        parts.append(FilePart(part, list(warnings), footprints))
    return parts


def _fields(symbol: Optional[SymbolDef], details: Dict[str, str]) -> FieldSet:
    """Return what the symbol says about itself, and what else came with it."""
    said = {}
    for prop in symbol.properties if symbol else ():
        # SnapEDA writes line breaks as "\n".
        text = " ".join(prop.value.replace("\\n", " ").split())
        if text and text != "~":
            said[prop.key] = text
    fields, more = normalize_fields(said), normalize_fields(details)
    if not normalize_fields({**said, "Value": ""}).mpn:  # then its value was taken for one
        fields.mpn = more.mpn or fields.mpn
    for key in ("manufacturer", "digikey_pn", "mouser_pn", "lcsc_pn", "description", "package"):
        if not getattr(fields, key):
            setattr(fields, key, getattr(more, key))
    if fields.datasheet in ("", "~"):
        fields.datasheet = more.datasheet
    if symbol and not fields.value:
        fields.value = fields.mpn or symbol.name
    return fields


def _details(files: Sequence[Path]) -> Dict[str, str]:
    """Return what text files say, as ``Name: value`` lines or as a table with one row."""
    found: Dict[str, str] = {}
    for file in files:
        lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
        if lines and "," in lines[0]:
            row = next((line for line in lines[1:] if line.strip()), "")
            pairs = zip(*([cell.strip().strip('"') for cell in line.split(",")] for line in (lines[0], row)))
        else:
            pairs = (match.groups() for line in lines if (match := re.match(r"([A-Za-z_/ -]{2,40}?)\s*[=:]\s*(.+)", line.strip())))
        found.update({key: value.strip() for key, value in pairs if key and value.strip()})
    return found


def _footprint_for(symbol: Optional[SymbolDef], link: str, footprints: Dict[str, str], only_symbol: bool) -> str:
    """Return the name of the footprint that belongs to a symbol."""
    names = {name.lower(): name for name in footprints}
    for wanted in (link.rpartition(":")[2], symbol.name if symbol else ""):
        if wanted.lower() in names:
            return names[wanted.lower()]
    if not footprints or not only_symbol and len(footprints) > 1:
        return ""
    first = next(iter(footprints))
    if only_symbol or symbol is None:
        return first
    match = check_pins_and_pads(serialize(symbol.to_tree()), footprints[first])
    return first if match and match.matches else ""


def _models_for(names: Sequence[str], footprint: str, models: List[Path], only_symbol: bool) -> List[Path]:
    """Return the 3D models that belong to a footprint."""
    wanted = {_plain(name) for name in names if name}
    for node in parse(footprint) if footprint else ():
        if isinstance(node, list) and node[:1] == ["model"]:
            path = str(node[1])
            wanted.add(_plain((PureWindowsPath if "\\" in path else PurePosixPath)(path).stem))
    named = [model for model in models if _plain(model.stem) in wanted]
    return named or (models if only_symbol else [])
