"""What the window asks about the libraries in KiCad's list: what is wrong with them, and its repair.

A part of :class:`~kiassist_utils.main.KiAssistAPI`, in a file of its own.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .kicad.library_health import OwnLibrary, Repair, check, last_copy, plan_repair, put_back
from .kicad.session import KiCadError
from .kicad_parser.library import LibraryDiscovery, LibraryEntry, is_from_kicad

#: The kinds of libraries that KiAssist can read; others come from databases, sites or older programs.
_READABLE = ("KiCad",)
#: Repairs that were shown and may still be made.
_KEPT = 4


class LibraryCalls:
    """The calls about the user's libraries, those of the project, and KiCad's."""

    _project_dir: Optional[str]
    _libraries_changed: Callable[[], None]

    def _start_library_calls(self) -> None:
        self._repairs: "OrderedDict[str, Repair]" = OrderedDict()
        self._repair_lock = threading.Lock()

    def _listed(self) -> List[Tuple[LibraryEntry, bool]]:
        """Return KiCad's list of libraries, and which of them hold symbols."""
        discovery = LibraryDiscovery(self._project_dir)
        return [
            *((entry, True) for entry in discovery.list_symbol_libraries()),
            *((entry, False) for entry in discovery.list_footprint_libraries()),
        ]

    def _own_library(self, name: str) -> OwnLibrary:
        """Return the files of a library in KiCad's list.

        Raises:
            KiCadError: KiCad does not list it, or its files are gone.
        """
        env = {"KIPRJMOD": str(self._project_dir)} if self._project_dir else {}
        files = {has_symbols: entry.resolved_path(env) for entry, has_symbols in self._listed() if entry.nickname == name and entry.plugin_type in _READABLE}
        if not any(files.values()):
            raise KiCadError(f"The files of the library {name} are not there." if files else f"KiCad has no library {name} that can be read.")
        return OwnLibrary(name, files.get(True), files.get(False))

    def list_libraries(self) -> Dict[str, Any]:
        """Return the libraries of the user and of the project, and the names of those that come with KiCad."""
        everywhere = LibraryDiscovery(None)
        shared = {(entry.nickname, entry.uri) for entry in (*everywhere.list_symbol_libraries(), *everywhere.list_footprint_libraries())}
        env = {"KIPRJMOD": str(self._project_dir)} if self._project_dir else {}
        own: Dict[str, Dict[str, Any]] = {}
        from_kicad = set()
        for entry, has_symbols in self._listed():
            if is_from_kicad(entry.uri):
                from_kicad.add(entry.nickname)
                continue
            library = own.setdefault(entry.nickname, {
                "id": entry.nickname, "group": "yours" if (entry.nickname, entry.uri) in shared else "project",
                "symbols": "", "footprints": "", "problem": "", "readable": False,
            })
            path = entry.expanded(env)
            library["symbols" if has_symbols else "footprints"] = path
            if entry.plugin_type not in _READABLE:
                library["problem"] = library["problem"] or (
                    "It is from KiCad 5 or older. KiCad reads it, but cannot change it. Preferences > Manage Symbol Libraries > Migrate Libraries makes a new one."
                    if entry.plugin_type.lower() == "legacy" else f"It is of the kind {entry.plugin_type}, which KiAssist does not look into."
                )
            elif Path(path).exists():
                library["readable"] = True
            else:
                library["problem"] = f"KiCad lists {path}, and there is nothing."
        return {
            "success": True, "libraries": sorted(own.values(), key=lambda library: str(library["id"]).lower()),
            "from_kicad": sorted(from_kicad, key=str.lower),
        }

    def check_library(self, name: str) -> Dict[str, Any]:
        """Say what goes wrong in KiCad with the parts of a library."""
        try:
            library = self._own_library(name)
            from_kicad = any(is_from_kicad(entry.uri) for entry, _ in self._listed() if entry.nickname == name)
            found = check(library, self._project_dir, ask_kicad=not from_kicad).to_dict()
        except (KiCadError, OSError, ValueError) as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, "health": {**found, "from_kicad": from_kicad, "undo": self._undo(library)}}

    @staticmethod
    def _undo(library: OwnLibrary) -> str:
        """Say when the repair was that can be taken back, or ``""``."""
        copy = last_copy(library)
        return datetime.fromtimestamp(copy.stat().st_mtime).isoformat(timespec="minutes") if copy else ""

    def show_library_repair(self, name: str, parts: Sequence[str] = ()) -> Dict[str, Any]:
        """Work out the repair of some parts, or of all when none are named, and show what it changes."""
        try:
            if any(is_from_kicad(entry.uri) for entry, _ in self._listed() if entry.nickname == name):
                raise KiCadError("The libraries that come with KiCad are not changed. An update of KiCad would bring the old ones back.")
            repair = plan_repair(self._own_library(name), set(parts) or None, self._project_dir)
        except (KiCadError, OSError, ValueError) as exc:
            return {"success": False, "error": str(exc)}
        with self._repair_lock:
            self._repairs[repair.id] = repair
            while len(self._repairs) > _KEPT:
                self._repairs.popitem(last=False)
        return {"success": True, "repair": repair.to_dict()}

    def make_library_repair(self, repair_id: str) -> Dict[str, Any]:
        """Copy the library, and make the repair that was shown."""
        with self._repair_lock:
            repair = self._repairs.pop(repair_id, None)
        try:
            if repair is None:
                raise KiCadError("This repair was shown some time ago. Look at it again.")
            folder = repair.make()
        except (KiCadError, OSError) as exc:
            return {"success": False, "error": str(exc)}
        self._libraries_changed()
        return {"success": True, "copy": str(folder)}

    def undo_library_repair(self, name: str) -> Dict[str, Any]:
        """Put the files of a library back as they were before its last repair."""
        try:
            put_back(self._own_library(name))
        except (KiCadError, OSError) as exc:
            return {"success": False, "error": str(exc)}
        self._libraries_changed()
        return {"success": True}
