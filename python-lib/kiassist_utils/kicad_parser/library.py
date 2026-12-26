"""KiCad library discovery utilities.

Reads KiCad's ``sym-lib-table`` and ``fp-lib-table`` library table files to
discover all available symbol and footprint libraries, resolving library
nicknames to absolute file paths.

Library tables are searched in the following priority order:

1. Project-local table (``<project_dir>/sym-lib-table`` or
   ``<project_dir>/fp-lib-table``).
2. KiCad global user table (``<kicad_config_dir>/sym-lib-table`` or
   ``<kicad_config_dir>/fp-lib-table``).
3. The table KiCad is installed with, as long as the user has none.  KiCad
   writes the user's table when its symbol or footprint editor is first opened.

Typical usage::

    disc = LibraryDiscovery()
    sym_libs = disc.list_symbol_libraries()
    path = disc.resolve_symbol_library("Device")
"""

from __future__ import annotations

import json
import os
import platform
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

from .sexpr import parse, SExpr
from ._helpers import _find, _find_all

#: ``${KIPRJMOD}``, or ``$(KIPRJMOD)`` in older files.
_VARIABLE = re.compile(r"\$[{(](\w+)[})]")

# ---------------------------------------------------------------------------
# Module-local helper utilities
# ---------------------------------------------------------------------------


def _atom(tree: List[SExpr], tag: str, default: str = "") -> str:
    child = _find(tree, tag)
    if child is None or len(child) < 2:
        return default
    return str(child[1])


# ---------------------------------------------------------------------------
# Platform-specific KiCad config directory
# ---------------------------------------------------------------------------


def _find_latest_version_dir(base: Path) -> Optional[Path]:
    """Return the highest versioned kicad sub-directory under *base*.

    Scans for directories whose names look like ``X.Y`` (e.g. ``10.0``,
    ``11.0``) and returns the one with the highest version number.
    Only KiCad 10+ is supported; directories with major version < 10 are
    ignored.  Directories ending in ``.99`` are skipped because KiCad
    uses ``x.99`` for nightly / development builds which may have
    incomplete configurations.
    """
    best: Optional[Path] = None
    best_ver: tuple = (0,)
    if not base.is_dir():
        return None
    for child in base.iterdir():
        if not child.is_dir():
            continue
        parts = child.name.split(".")
        try:
            ver = tuple(int(p) for p in parts)
        except ValueError:
            continue
        # Only support KiCad 10+
        if ver[0] < 10:
            continue
        # Skip nightly/dev builds (e.g. 10.99, 11.99)
        if ver[-1] == 99:
            continue
        if ver > best_ver:
            best_ver = ver
            best = child
    return best


def _kicad_config_dir() -> Path:
    """Return the platform-specific KiCad user configuration directory."""
    system = platform.system()
    if override := os.environ.get("KICAD_CONFIG_HOME", ""):
        base = Path(override)
    elif system == "Windows":
        appdata = os.environ.get("APPDATA", "")
        base = Path(appdata) / "kicad"
    elif system == "Darwin":
        base = Path.home() / "Library" / "Preferences" / "kicad"
    else:
        # Linux / other POSIX
        xdg_config = os.environ.get("XDG_CONFIG_HOME", "")
        if xdg_config:
            base = Path(xdg_config) / "kicad"
        else:
            base = Path.home() / ".config" / "kicad"
    latest = _find_latest_version_dir(base)
    return latest if latest else base / "10.0"


def _documents_folder() -> Path:
    """Return the user's folder for documents, which Windows lets them move."""
    if platform.system() == "Windows":
        import winreg

        try:
            with winreg.OpenKey(  # type: ignore[attr-defined]
                winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",  # type: ignore[attr-defined]
            ) as key:
                return Path(os.path.expandvars(winreg.QueryValueEx(key, "Personal")[0]))  # type: ignore[attr-defined]
        except OSError:
            pass
    return Path.home() / "Documents"


def kicad_documents_dir() -> Path:
    """Return the folder in which KiCad keeps the user's own libraries and plugins."""
    desktop = platform.system() in ("Windows", "Darwin")
    if override := os.environ.get("KICAD_DOCUMENTS_HOME", ""):
        base = Path(override)
    elif desktop:
        base = _documents_folder()
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / ("KiCad" if desktop else "kicad") / _kicad_config_dir().name


def is_from_kicad(uri: str) -> bool:
    """Say if a library in KiCad's list is one of those that come with KiCad."""
    return bool(re.match(r"\$\{KICAD\d*_(?:SYMBOL|FOOTPRINT)_DIR\}", uri))


def _kicad_install_share_dir() -> Optional[Path]:
    """Attempt to locate the KiCad installation share directory.

    Scans for the highest installed version (e.g. 10.0, 9.0, 8.0) and
    returns ``None`` when KiCad is not installed or the directory cannot
    be determined.
    """
    system = platform.system()
    if system == "Windows":
        prog = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        kicad_base = Path(prog) / "KiCad"
        # Try versioned sub-directory first (e.g. KiCad/10.0/share/kicad)
        ver_dir = _find_latest_version_dir(kicad_base)
        if ver_dir:
            share = ver_dir / "share" / "kicad"
            if share.exists():
                return share
        # Fallback: un-versioned layout
        share = kicad_base / "share" / "kicad"
        if share.exists():
            return share
    elif system == "Darwin":
        candidates = [
            Path("/Applications/KiCad/KiCad.app/Contents/SharedSupport"),
            Path("/usr/local/share/kicad"),
        ]
        for c in candidates:
            if c.exists():
                return c
    else:
        candidates = [
            Path("/usr/share/kicad"),
            Path("/usr/local/share/kicad"),
            Path("/opt/kicad/share/kicad"),
        ]
        for c in candidates:
            if c.exists():
                return c
    return None


def stock_library_table(table_filename: str) -> Optional[Path]:
    """Return the library table KiCad is installed with, if it is there."""
    share = _kicad_install_share_dir()
    table = share / "template" / table_filename if share else None
    return table if table and table.is_file() else None


# ---------------------------------------------------------------------------
# LibraryEntry — one row in a lib table
# ---------------------------------------------------------------------------


@dataclass
class LibraryEntry:
    """One entry in a KiCad library table (sym-lib-table or fp-lib-table).

    Attributes:
        nickname:    Short library name used as prefix (e.g. ``"Device"``).
        uri:         Raw URI from the table, possibly containing KiCad
                     variable substitutions (e.g. ``"${KICAD8_SYMBOL_DIR}/…"``).
        plugin_type: Library plugin type (``"KiCad"``, ``"Legacy"``, ``"SCH_LIB_PLUGIN_CACHE"``).
        options:     Additional options string.
        description: Human-readable description.
    """

    nickname: str = ""
    uri: str = ""
    plugin_type: str = "KiCad"
    options: str = ""
    description: str = ""

    def expanded(self, env: Optional[Dict[str, str]] = None) -> str:
        """Return *uri* with every KiCad variable that is known replaced by its folder."""
        folders = {**_default_env(), **user_variables(), **(env or {})}
        return _VARIABLE.sub(lambda variable: folders.get(variable[1], variable[0]), self.uri)

    def resolved_path(self, env: Optional[Dict[str, str]] = None) -> Optional[Path]:
        """Resolve *uri* to an absolute :class:`Path`.

        KiCad variable substitutions (``${VAR}``) are expanded using *env*
        if provided, with a best-effort fallback to known KiCad paths.

        Args:
            env: Optional mapping of variable name → directory path.

        Returns:
            Resolved :class:`Path`, or ``None`` if resolution failed.
        """
        p = Path(self.expanded(env))
        return p if p.exists() else None


def user_variables() -> Dict[str, str]:
    """Return the folders the user gave a name under Preferences > Configure Paths."""
    settings = _kicad_config_dir() / "kicad_common.json"
    try:
        return dict(_read_variables(settings, settings.stat().st_mtime_ns))
    except OSError:
        return {}


@lru_cache(maxsize=8)
def _read_variables(settings: Path, _changed: int) -> Dict[str, str]:
    try:
        found = json.loads(settings.read_text(encoding="utf-8"))["environment"]["vars"]
        return {name: folder for name, folder in found.items() if isinstance(folder, str) and folder}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


@lru_cache(maxsize=1)
def _default_env() -> Dict[str, str]:
    """Return a best-effort mapping of common KiCad path variables.

    This includes built-in KiCad directory variables (e.g.
    ``KICAD_SYMBOL_DIR``) **and** any custom path variables the user has
    defined in KiCad's ``kicad_common.json`` (stored under the
    ``environment.vars`` key).
    """
    # --- Custom user variables from kicad_common.json ---
    env: Dict[str, str] = user_variables()

    # --- Built-in KiCad installation directories ---
    share = _kicad_install_share_dir()
    if share:
        sym_dir = str(share / "symbols")
        fp_dir = str(share / "footprints")
        model_dir = str(share / "3dmodels")
        template_dir = str(share / "template")
        # KiCad 10+ variable names
        for ver in ("", "10", "11", "12"):
            prefix = f"KICAD{ver}" if ver else "KICAD"
            env[f"{prefix}_SYMBOL_DIR"] = sym_dir
            env[f"{prefix}_FOOTPRINT_DIR"] = fp_dir
            env[f"{prefix}_3DMODEL_DIR"] = model_dir
            env[f"{prefix}_TEMPLATE_DIR"] = template_dir
    return env


# ---------------------------------------------------------------------------
# 3D models
# ---------------------------------------------------------------------------

#: Files of older versions name the models of that version, and KiCad takes its own instead.
_KICAD_MODELS = re.compile(r"KICAD\d*_3DMODEL_DIR|KISYS3DMOD")


def find_model(
    name: str, footprints: Optional[str | os.PathLike] = None, project_dir: Optional[str | os.PathLike] = None,
) -> Optional[Path]:
    """Return the file that KiCad takes for the 3D model *name* of a footprint, or ``None`` if there is none.

    Args:
        name:        As written in the footprint.
        footprints:  The folder of the footprint's library.
        project_dir: The project the footprint is used in.
    """
    folders = {**_default_env(), **user_variables()}
    if project_dir:
        folders["KIPRJMOD"] = str(project_dir)
    own_models = folders.get("KICAD_3DMODEL_DIR", "")

    def folder_of(variable: "re.Match[str]") -> str:
        if _KICAD_MODELS.fullmatch(variable[1]) and variable[1] not in folders:
            return own_models or variable[0]
        return folders.get(variable[1]) or os.environ.get(variable[1]) or variable[0]

    path = Path(_VARIABLE.sub(folder_of, name).replace("\\", "/"))
    places = [Path()] if path.is_absolute() else [
        Path(place) for place in (project_dir, footprints, own_models) if place
    ]
    return next((place / path for place in places if (place / path).is_file()), None)


def model_is_lost(
    name: str, footprints: Optional[str | os.PathLike] = None, project_dir: Optional[str | os.PathLike] = None,
) -> bool:
    """Say if KiCad finds no 3D model for *name*, see :func:`find_model`.

    A model inside the footprint file, or one behind an alias of the 3D
    viewer's search paths, is left alone.  So are KiCad's own models on a
    computer that does not have them, which is nothing to repair in a library.
    """
    if name.startswith(("kicad-embed://", ":")):
        return False
    variable, own_models = _VARIABLE.match(name), _default_env().get("KICAD_3DMODEL_DIR")
    if variable and _KICAD_MODELS.fullmatch(variable[1]) and not (own_models and Path(own_models).is_dir()):
        return False
    return find_model(name, footprints, project_dir) is None


def model_in_library(name: str, footprints: str | os.PathLike) -> str:
    """Return where in the library the 3D model *name* is, although KiCad does not find it, or ``""``.

    KiAssist once wrote ``${FOOTPRINTLIB_DIR}/3dmodels/X.step``, a variable that
    KiCad does not have.  Other programs name the folder they were run in.
    """
    library = Path(footprints)
    path = Path(re.sub(r"^\$\{[^}]*\}/?", "", name.replace("\\", "/")))
    folders = [] if path.is_absolute() or ".." in path.parts else [path.parent]
    for folder in (*folders, Path("3dmodels"), Path()):
        try:
            files = {file.name.lower(): file.name for file in (library / folder).iterdir()}
        except OSError:
            continue
        for wanted in (path.name, f"{path.stem}.step", f"{path.stem}.stp"):
            if there := files.get(wanted.lower()):
                return (folder / there).as_posix()
    return ""


# ---------------------------------------------------------------------------
# Parse a lib-table file
# ---------------------------------------------------------------------------


def _parse_lib_table(path: Path, _depth: int = 0) -> List[LibraryEntry]:
    """Parse a ``sym-lib-table`` or ``fp-lib-table`` file.

    KiCad 10+ may include ``(type "Table")`` entries whose *uri* points
    to another lib-table file.  These are followed recursively (up to a
    reasonable depth limit).

    Args:
        path: Path to the library table file.

    Returns:
        List of :class:`LibraryEntry` instances.
    """
    if _depth > 5:
        return []  # guard against infinite recursion

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []

    try:
        tree = parse(text)
    except ValueError:
        return []

    entries: List[LibraryEntry] = []
    for lib_node in _find_all(tree, "lib"):
        entry = LibraryEntry(
            nickname=_atom(lib_node, "name"),
            uri=_atom(lib_node, "uri"),
            plugin_type=_atom(lib_node, "type", "KiCad"),
            options=_atom(lib_node, "options"),
            description=_atom(lib_node, "descr"),
        )
        if not entry.nickname:
            continue
        # KiCad 10+: follow nested table references
        if entry.plugin_type == "Table":
            # Expand ${VAR} substitutions before resolving the path
            resolved_uri = entry.uri
            for var, val in _default_env().items():
                resolved_uri = resolved_uri.replace(f"${{{var}}}", val)
            sub_path = Path(resolved_uri)
            if sub_path.is_file():
                entries.extend(_parse_lib_table(sub_path, _depth + 1))
        else:
            entries.append(entry)
    return entries


# ---------------------------------------------------------------------------
# LibraryDiscovery
# ---------------------------------------------------------------------------


class LibraryDiscovery:
    """Discovers KiCad symbol and footprint libraries.

    Reads project-local and global library tables and resolves nicknames to
    file paths.  Results are cached in-instance after the first call.

    Args:
        project_dir: Optional path to a KiCad project directory.  When
                     provided, project-local tables are searched first.
    """

    def __init__(self, project_dir: Optional[str | os.PathLike] = None) -> None:
        self._project_dir: Optional[Path] = Path(project_dir) if project_dir else None
        self._sym_entries: Optional[List[LibraryEntry]] = None
        self._fp_entries: Optional[List[LibraryEntry]] = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def list_symbol_libraries(self) -> List[LibraryEntry]:
        """Return all known symbol library entries.

        Returns:
            Merged list of project-local and global symbol libraries.
        """
        if self._sym_entries is None:
            self._sym_entries = self._load_entries("sym-lib-table")
        return list(self._sym_entries)

    def list_footprint_libraries(self) -> List[LibraryEntry]:
        """Return all known footprint library entries.

        Returns:
            Merged list of project-local and global footprint libraries.
        """
        if self._fp_entries is None:
            self._fp_entries = self._load_entries("fp-lib-table")
        return list(self._fp_entries)

    def list_own(self, table_filename: str) -> List[LibraryEntry]:
        """Return the libraries of the project itself, those in its own table."""
        return _parse_lib_table(self._project_dir / table_filename) if self._project_dir else []

    def resolve_symbol_library(self, nickname: str) -> Optional[Path]:
        """Return the resolved file path for symbol library *nickname*.

        Args:
            nickname: Library short name (e.g. ``"Device"``).

        Returns:
            Absolute :class:`Path` to the ``.kicad_sym`` file, or ``None`` if
            not found or the file does not exist.
        """
        env = {"KIPRJMOD": str(self._project_dir)} if self._project_dir else None
        for entry in self.list_symbol_libraries():
            if entry.nickname == nickname:
                return entry.resolved_path(env=env)
        return None

    def resolve_footprint_library(self, nickname: str) -> Optional[Path]:
        """Return the resolved file path for footprint library *nickname*.

        Args:
            nickname: Library short name (e.g. ``"Resistor_SMD"``).

        Returns:
            Absolute :class:`Path` to the ``.pretty`` directory, or ``None``
            if not found or the directory does not exist.
        """
        env = {"KIPRJMOD": str(self._project_dir)} if self._project_dir else None
        for entry in self.list_footprint_libraries():
            if entry.nickname == nickname:
                return entry.resolved_path(env=env)
        return None

    def invalidate_cache(self) -> None:
        """Clear cached library lists so they are re-read on next access."""
        self._sym_entries = None
        self._fp_entries = None

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _load_entries(self, table_filename: str) -> List[LibraryEntry]:
        """Load library entries from project-local and global tables.

        Project-local entries take precedence: if both tables define a
        nickname, only the project-local entry is returned.

        Args:
            table_filename: File name (``"sym-lib-table"`` or
                            ``"fp-lib-table"``).

        Returns:
            Merged, deduplicated list of :class:`LibraryEntry` instances.
        """
        entries: Dict[str, LibraryEntry] = {}

        # 1. Global user table, or KiCad's own while the user has none
        global_table: Optional[Path] = _kicad_config_dir() / table_filename
        if not global_table.is_file():
            global_table = stock_library_table(table_filename)
        for entry in _parse_lib_table(global_table) if global_table else []:
            entries[entry.nickname] = entry

        # 2. Project-local table (overrides global)
        if self._project_dir:
            local_table = self._project_dir / table_filename
            for entry in _parse_lib_table(local_table):
                entries[entry.nickname] = entry

        return list(entries.values())
