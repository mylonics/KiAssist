"""Puts a part into libraries, so that KiCad finds all of it.

A part is a symbol, a footprint and a 3D model that name each other: the symbol
says ``library:footprint``, the footprint says where its model is, and KiCad
only knows a library that is in one of its two lists.  Everything that saves a
part goes through :func:`save_part`, which sees to these three things.

New parts go into the project by default, see :func:`project_target`.  KiCad's
Remote Symbols panel saves parts itself; both use the same files, so it makes
no difference which of them saved a part.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

from ..kicad import session
from ..kicad.session import KiCadError
from ..kicad.setup import library_prefix
from ..kicad_parser.library import LibraryDiscovery, LibraryEntry, _kicad_config_dir, _parse_lib_table
from ..kicad_parser.sexpr import QStr, parse, serialize
from ..kicad_parser.symbol_lib import SymbolLibrary
from .library_writer import (
    _safe_fp_name, _safe_sym_name, name_models, write_footprint_to_library, write_symbol_to_library,
)
from .models import ImportedComponent, ImportResult
from .pin_pads import check_pins_and_pads

logger = logging.getLogger(__name__)

Kind = Literal["sym", "fp"]
#: What to do when the library already has something of this name: put it in as
#: ``name_2``, replace what is there, or use what is there.
Existing = Literal["add", "replace", "keep"]

_TABLES: Dict[Kind, Tuple[str, str]] = {"sym": ("sym-lib-table", "sym_lib_table"), "fp": ("fp-lib-table", "fp_lib_table")}
#: What KiAssist calls the library, to which KiCad adds a prefix of its own.
PANEL_LIBRARY = "Parts"


class PinMismatch(KiCadError):
    """The symbol has pins that the footprint has no pad for, so nothing was saved."""

    def __init__(self, match: Any) -> None:
        super().__init__(match.error())
        self.match = match


@dataclass(frozen=True)
class Library:
    """One library, by the name KiCad knows it by."""

    nickname: str
    path: Path


@dataclass(frozen=True)
class Target:
    """Where a part goes."""

    symbols: Optional[Library] = None
    footprints: Optional[Library] = None
    #: By default a folder inside the footprint library.
    models: Optional[Path] = None
    #: The project that is open, for libraries that belong to it.
    project: Optional[Path] = None


@dataclass
class SavedPart:
    """What was saved, and under which names."""

    symbol: str = ""  #: ``library:name``, also when it was there before
    symbol_name: str = ""
    symbol_path: str = ""
    footprint: str = ""  #: ``library:name`` that the symbol asks for
    footprint_path: str = ""
    model_paths: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


# ------------------------------------------------------------- KiCad's panel


@dataclass(frozen=True)
class PanelFolders:
    """Where KiCad's Remote Symbols panel saves what it gets."""

    root: Path
    prefix: str
    #: In the list of all projects instead of that of the open one.
    for_all_projects: bool = False

    @property
    def nickname(self) -> str:
        return f"{self.prefix}_{PANEL_LIBRARY.lower()}"

    @property
    def symbols(self) -> Library:
        return Library(self.nickname, self.root / "symbols" / f"{self.nickname}.kicad_sym")

    @property
    def footprints(self) -> Library:
        return Library(self.nickname, self.root / "footprints" / f"{self.nickname}.pretty")

    @property
    def models(self) -> Path:
        return self.root / f"{self.prefix}_3d"


def panel_folders(project_dir: str | os.PathLike) -> PanelFolders:
    """Return where KiCad's panel saves parts of the project in *project_dir*, by the user's settings."""
    try:
        settings = json.loads((_kicad_config_dir() / "eeschema.json").read_text(encoding="utf-8"))["remote_symbols"]
    except (OSError, ValueError, KeyError, TypeError):
        settings = {}
    if not isinstance(settings, dict):
        settings = {}
    project = Path(project_dir)
    # LibraryEntry knows KiCad's variables; the folder does not have to exist yet.
    folder = LibraryEntry(uri=str(settings.get("destination_dir") or "")).expanded({"KIPRJMOD": str(project)}).strip()
    prefix = re.sub(r"[:/\\\s]", "_", library_prefix(settings).lower())
    root = Path(folder) if folder and "${" not in folder else project / "RemoteLibrary"
    return PanelFolders(root, prefix, bool(settings.get("add_to_global_table")))


# ------------------------------------------------------------------- targets


def project_target(project_dir: str | os.PathLike) -> Target:
    """Return the libraries of the project, those that KiCad's panel uses too."""
    folders, project = panel_folders(project_dir), Path(project_dir)
    if not folders.root.is_relative_to(project):  # the user has the panel save somewhere else
        folders = PanelFolders(project / "RemoteLibrary", folders.prefix)
    return Target(folders.symbols, folders.footprints, folders.models, project)


def named_target(
    discovery: LibraryDiscovery, project_dir: Optional[str | os.PathLike] = None, *,
    symbols: str = "", footprints: str = "", models_dir: str | os.PathLike = "",
) -> Target:
    """Return libraries that the user chose, each by its name in KiCad or by its path.

    Raises:
        KiCadError: KiCad knows no library of that name.
    """
    project = Path(project_dir) if project_dir else None
    return Target(
        _find_library(discovery, "sym", symbols, project), _find_library(discovery, "fp", footprints, project),
        Path(models_dir) if models_dir else None, project,
    )


def _entries(discovery: LibraryDiscovery, kind: Kind) -> List[LibraryEntry]:
    return discovery.list_symbol_libraries() if kind == "sym" else discovery.list_footprint_libraries()


def _same(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _find_library(discovery: LibraryDiscovery, kind: Kind, wanted: str, project: Optional[Path]) -> Optional[Library]:
    if not wanted:
        return None
    env = {"KIPRJMOD": str(project)} if project else {}
    known = {entry.nickname: Path(entry.expanded(env)) for entry in _entries(discovery, kind)}
    if wanted in known:
        return Library(wanted, known[wanted])
    path = Path(wanted).expanduser()
    if path.suffix not in (".kicad_sym", ".pretty") and not path.is_absolute():
        raise KiCadError(f"KiCad has no {'symbol' if kind == 'sym' else 'footprint'} library {wanted}.")
    for nickname, place in known.items():
        if _same(place, path):
            return Library(nickname, path)
    # KiCad does not know it yet, and two libraries cannot have one name.
    name, number = path.stem, 2
    while name in known:
        name, number = f"{path.stem}_{number}", number + 1
    return Library(name, path)


# ----------------------------------------------------------- KiCad's two lists


def _write_table(file: Path, tag: str, rows: List[Tuple[str, str]]) -> None:
    """Add *rows* of name and address to a library table, leaving the rest of the file as it is."""
    text = file.read_text(encoding="utf-8") if file.is_file() else f"({tag}\n  (version 7)\n)\n"
    tree = parse(text)
    if not isinstance(tree, list) or not tree or tree[0] != tag:
        raise ValueError(f"{file} is no library table")
    added = "".join(
        "  " + serialize([
            "lib", ["name", QStr(name)], ["type", QStr("KiCad")], ["uri", QStr(uri)], ["options", QStr("")],
            ["descr", QStr("Parts added by KiAssist")],
        ]).replace("\n", " ") + "\n"
        for name, uri in rows
    )
    end = text.rstrip().rfind(")")
    text = text[:end].rstrip() + "\n" + added + ")\n"
    parse(text)
    file.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=file.parent, prefix=f".{file.name}-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as new:
            new.write(text)
        if file.exists():
            os.chmod(name, file.stat().st_mode & 0o777)
        else:
            os.chmod(name, 0o644)
        os.replace(name, file)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


def register(library: Library, kind: Kind, project: Optional[Path]) -> str:
    """Put *library* into KiCad's list if it is in none, and return what the user has to know about that.

    A library inside the project goes into the project's list, any other into
    the list for all projects.  An open KiCad reads the library again.
    """
    table, tag = _TABLES[kind]
    what = "symbol" if kind == "sym" else "footprint"
    menu = f"Preferences > Manage {what.capitalize()} Libraries"
    by_hand = f"KiCad does not know the {what} library {library.nickname} yet. Add {library.path} in KiCad under {menu}."
    env = {"KIPRJMOD": str(project)} if project else {}
    ours = project is not None and library.path.is_relative_to(project)
    known = next((e for e in _entries(LibraryDiscovery(project_dir=project), kind) if e.nickname == library.nickname), None)
    if known is None or not _same(Path(known.expanded(env)), library.path):
        if ours:
            file, uri = project / table, "${KIPRJMOD}/" + library.path.relative_to(project).as_posix()
            if any(entry.nickname == library.nickname for entry in _parse_lib_table(file)):
                return f"The project already has a {what} library {library.nickname} in another place."
        else:
            file, uri = _kicad_config_dir() / table, library.path.resolve().as_posix()
            # KiCad makes this list, with its own libraries in it, when it is first needed.
            if known or not file.is_file():
                return by_hand
        try:
            _write_table(file, tag, [(library.nickname, uri)])
        except (OSError, ValueError) as exc:
            logger.warning("Could not add %s to %s: %s", library.nickname, file, exc)
            return by_hand
    if _read_again(library, kind, project if _in_table(project, table, library) else None):
        return ""
    return (
        f"KiCad is open and still has its old list of libraries. The new library {library.nickname} shows up there after "
        f"KiCad was started again, or when you open {menu}."
    )


def _in_table(project: Optional[Path], table: str, library: Library) -> bool:
    return project is not None and any(e.nickname == library.nickname for e in _parse_lib_table(project / table))


def _read_again(library: Library, kind: Kind, project: Optional[Path]) -> bool:
    """Have every open KiCad read *library* again, and return whether they all know it.

    Without *project* the library is in the list for all projects.
    """
    if not session.editor_sockets():
        return True
    from kipy.errors import KiCadError as KipyError, LibraryCommandError
    from kipy.proto.common.types.library_types_pb2 import LibraryTableScope, LibraryType

    known = True
    for editor in session.running_editors(timeout_ms=1_000):
        if editor.busy or (project and not (editor.project_dir and _same(Path(editor.project_dir), project))):
            continue
        try:
            with session.connect(editor.socket, timeout_ms=2_000) as kicad:
                kicad.reload_library(
                    LibraryType.LT_SYMBOL if kind == "sym" else LibraryType.LT_FOOTPRINT,
                    LibraryTableScope.LTS_PROJECT if project else LibraryTableScope.LTS_GLOBAL, [library.nickname],
                )
        except LibraryCommandError:
            known = False
        except KipyError as exc:
            logger.debug("KiCad did not read %s again: %s", library.nickname, exc)
    return known


# -------------------------------------------------------------------- saving


@dataclass(frozen=True)
class WhatIsThere:
    """What the libraries of a target have under the name of a part."""

    name: str
    symbol: bool = False
    footprint: bool = False
    model: bool = False


def _models_folder(target: Target) -> Optional[Path]:
    return target.models or (target.footprints.path / "3dmodels" if target.footprints else None)


def look_up(name: str, target: Target) -> WhatIsThere:
    """Say what *target* already has of the part *name*."""
    safe, models = _safe_sym_name(name), _models_folder(target)
    return WhatIsThere(
        safe,
        bool(target.symbols and _symbol_in(target.symbols, safe)),
        bool(target.footprints and (target.footprints.path / f"{safe}.kicad_mod").is_file()),
        bool(models and any((models / f"{safe}{suffix}").is_file() for suffix in (".step", ".stp", ".wrl"))),
    )


def _symbol_in(library: Library, name: str) -> Optional[str]:
    """Return the text of the symbol *name* in *library*, or ``None``."""
    if not library.path.exists():
        return None
    try:
        symbol = SymbolLibrary.load(library.path).standalone(name)
    except ValueError as exc:
        logger.warning("Could not read %s: %s", library.path, exc)
        return None
    return serialize(symbol.to_tree()) if symbol else None


def _footprint_text(link: str, target: Target) -> str:
    """Return the text of the footprint *link*, ``library:name``, or ``""`` if it cannot be read."""
    library, _, name = link.partition(":")
    if not name:
        return ""
    folder: Optional[Path] = None
    if target.footprints and target.footprints.nickname == library:
        folder = target.footprints.path
    else:
        folder = LibraryDiscovery(project_dir=target.project).resolve_footprint_library(library)
    try:
        return (folder / f"{name}.kicad_mod").read_text(encoding="utf-8") if folder else ""
    except OSError:
        return ""


def save_part(
    part: ImportedComponent, target: Target, *, symbol: Existing = "add", footprint: Existing = "add",
    model: Existing = "add", allow_pin_mismatch: bool = False,
) -> SavedPart:
    """Save *part* into the libraries of *target*, and make sure that KiCad knows them.

    The footprint comes first: the symbol has to name it, and it can get
    another name than the part when there is one of that name already.

    Raises:
        PinMismatch: The symbol does not fit the footprint.  Nothing was saved.
        KiCadError:  Something could not be saved.  The text says what was.
    """
    if not part.symbol_sexpr and not part.footprint_sexpr and (target.symbols or target.footprints):
        raise KiCadError(f"There is no symbol and no footprint for {part.name}, so there is nothing to save.")
    saved = SavedPart()
    link = part.fields.footprint if ":" in part.fields.footprint else ""
    own_footprint = target.footprints is not None and bool(part.footprint_sexpr)
    if own_footprint and footprint == "keep":
        there = f"{_safe_fp_name(part.name)}.kicad_mod"
        if not (target.footprints.path / there).is_file():
            raise KiCadError(f"There is no {there} in {target.footprints.nickname} to use.")
        link = f"{target.footprints.nickname}:{_safe_fp_name(part.name)}"

    footprint_text = part.footprint_sexpr if own_footprint and footprint != "keep" else _footprint_text(link, target)
    write_symbol = target.symbols is not None and bool(part.symbol_sexpr) and symbol != "keep"
    if write_symbol and footprint_text:
        match = check_pins_and_pads(part.symbol_sexpr, footprint_text)
        if match is not None:
            if not match.matches and not allow_pin_mismatch:
                raise PinMismatch(match)
            if note := match.error() or match.warning():
                saved.warnings.append(note)

    if own_footprint and footprint != "keep":
        try:
            _, file, models = write_footprint_to_library(
                part, target.footprints.path, models_dir=target.models, overwrite=footprint == "replace",
                overwrite_models=model == "replace", skip_models=model == "keep",
                project_dir=target.project if _in_project(target.footprints, target) else None,
            )
        except Exception as exc:  # noqa: BLE001 - without its footprint the symbol would point nowhere
            raise KiCadError(f"The footprint could not be saved, so the symbol was not saved either: {exc}") from exc
        saved.footprint_path, saved.model_paths = file, [str(path) for path in models]
        link = f"{target.footprints.nickname}:{Path(file).stem}"
        saved.warnings.append(register(target.footprints, "fp", target.project))
    saved.footprint = link
    if write_symbol and not link:
        saved.warnings.append(
            f"The symbol has no footprint. {part.fields.footprint} does not say in which library it is."
            if part.fields.footprint else "The symbol has no footprint."
        )
    part.fields.footprint = link

    if write_symbol:
        try:
            done, name = write_symbol_to_library(part, target.symbols.path, overwrite=symbol == "replace")
            if not done:
                raise KiCadError(name)
        except Exception as exc:  # noqa: BLE001
            more = " The footprint was saved." if saved.footprint_path else ""
            raise KiCadError(f"The symbol could not be saved: {exc}.{more}") from exc
        part.symbol_path = target.symbols.path
        saved.symbol_name, saved.symbol_path = name, str(target.symbols.path)
        saved.warnings.append(register(target.symbols, "sym", target.project))
    elif target.symbols and part.symbol_sexpr:
        saved.symbol_name = _safe_sym_name(part.name)
    if saved.symbol_name and target.symbols:
        saved.symbol = f"{target.symbols.nickname}:{saved.symbol_name}"
    saved.warnings = list(dict.fromkeys(filter(None, saved.warnings)))
    return saved


# ----------------------------------------------------- for KiCad's panel to save


def _asset(kind: Literal["symbol", "footprint", "3dmodel"], name: str, content: bytes) -> Dict[str, str]:
    return {"type": kind, "name": name, "compression": "NONE", "content": base64.b64encode(content).decode("ascii")}


def panel_assets(part: ImportedComponent, project_dir: str | os.PathLike) -> List[Dict[str, str]]:
    """Return *part* the way KiCad's Remote Symbols panel takes it, to save it and put it on the cursor.

    KiCad writes the files as they are, over those of the same name.  So the
    symbol already has to name the footprint, and the footprint its model, by
    the places that KiCad is going to give them.
    """
    folders = panel_folders(project_dir)
    part = replace(part, fields=replace(part.fields))
    if ":" not in part.fields.footprint:
        part.fields.footprint = ""
    assets: List[Dict[str, str]] = []
    with tempfile.TemporaryDirectory(prefix="kiassist-part-", ignore_cleanup_errors=True) as folder:
        if part.footprint_sexpr:
            _, file, models = write_footprint_to_library(part, Path(folder) / "part.pretty", Path(folder) / "models")
            name = Path(file).stem
            text = Path(file).read_text(encoding="utf-8")
            if models:
                text = name_models(text, [folders.models / model.name for model in models], folders.footprints.path, project_dir)
            assets.append(_asset("footprint", name, text.encode("utf-8")))
            assets += [_asset("3dmodel", model.name, model.read_bytes()) for model in models]
            part.fields.footprint = f"{folders.footprints.nickname}:{name}"
        if part.symbol_sexpr:
            library = Path(folder) / "part.kicad_sym"
            _, name = write_symbol_to_library(part, library)
            assets.append(_asset("symbol", name, library.read_bytes()))
    return assets


def panel_assets_of(name: str, project_dir: str | os.PathLike) -> List[Dict[str, str]]:
    """Return the symbol *name* that the project already has, for KiCad's panel to put on the cursor again."""
    folders = panel_folders(project_dir)
    try:
        library = SymbolLibrary.load(folders.symbols.path)
        symbol = library.standalone(name)
    except (OSError, ValueError) as exc:
        raise KiCadError(f"The library {folders.nickname} could not be read: {exc}") from exc
    if symbol is None:
        raise KiCadError(f"There is no {name} in {folders.nickname} any more.")
    alone = SymbolLibrary(library.version, library.generator, library.generator_version, [symbol])
    return [_asset("symbol", name, alone.to_text().encode("utf-8"))]


def commit_import(
    component: ImportedComponent, target_sym_lib: Optional[str | Path], target_fp_lib_dir: Optional[str | Path],
    models_dir: Optional[str | Path] = None, overwrite: bool = False, project_dir: Optional[str | Path] = None,
) -> ImportResult:
    """Save *component* into the libraries at these paths; without any, nothing is saved."""
    try:
        target = named_target(
            LibraryDiscovery(project_dir=project_dir), project_dir, symbols=str(target_sym_lib or ""),
            footprints=str(target_fp_lib_dir or ""), models_dir=models_dir or "",
        )
        how: Existing = "replace" if overwrite else "add"
        saved = save_part(component, target, symbol=how, footprint=how, model=how, allow_pin_mismatch=True)
    except KiCadError as exc:
        return ImportResult(success=False, component=component, error=str(exc))
    component.model_paths = [Path(path) for path in saved.model_paths]
    return ImportResult(success=True, component=component, warnings=saved.warnings if target_sym_lib or target_fp_lib_dir else [])


def _in_project(library: Library, target: Target) -> bool:
    return target.project is not None and library.path.resolve().is_relative_to(target.project.resolve())
