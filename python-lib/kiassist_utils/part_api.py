"""What the dock's page "Parts" asks: a part with its pictures, putting it into the schematic, and what is open then.

A part of :class:`~kiassist_utils.main.KiAssistAPI`, in a file of its own.  A
part gets into the schematic in one of two ways:

* The page is KiCad's own Remote Symbols panel.  Then KiCad saves what
  :meth:`PartCalls.get_panel_part` returns and puts it on the cursor.
* Anywhere else, and for parts that KiCad's libraries have, KiAssist saves the
  part and places it next to what is selected.
"""

from __future__ import annotations

import base64
import logging
import tempfile
import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .cancellation import Cancelled, is_cancelled
from .design_api import DesignCalls
from .importer.models import ImportedComponent
from .importer.part_library import look_up, panel_assets, panel_assets_of, panel_folders, project_target, save_part
from .importer.pin_pads import check_pins_and_pads, footprint_pad_numbers, symbol_pin_numbers
from .kicad.bom import buying_details, field_for
from .kicad.circuit import Part, read_circuit, reference_key
from .kicad.cli import find_kicad_cli, run_kicad_cli
from .kicad.design import editor_of, find_design
from .kicad.drafts import drafts
from .kicad.session import KiCadError, find_open, open_document
from .kicad_parser.library import LibraryDiscovery
from .kicad_parser.sexpr import QStr, parse, serialize
from .kicad_parser.symbol_lib import SymbolDef, SymbolLibrary

logger = logging.getLogger(__name__)

#: Parts that were looked at last.  One may take some megabytes, for its 3D model.
_KEPT = 6
_NO_PROJECT = "Open a project first. The part goes into its library."
_NO_SCHEMATIC = "Open a project with a schematic first."


@dataclass
class LoadedPart:
    """A part that was fetched but is not saved yet."""

    part: ImportedComponent
    #: Holds its 3D model.
    folder: "tempfile.TemporaryDirectory[str]"
    warnings: List[str]
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])


def _svg(content: bytes) -> str:
    return "data:image/svg+xml;base64," + base64.b64encode(content).decode("ascii")


def _without_texts(footprint: str) -> str:
    """Return a footprint without its texts, which are mostly longer than the part and make it small on a picture."""
    tree = [node for node in parse(footprint) if not (isinstance(node, list) and node[:1] == ["fp_text"])]
    for node in tree:
        if isinstance(node, list) and node[:1] == ["property"] and len(node) > 2:
            node[2] = QStr("")
    return serialize(tree)


def _pictures(part: ImportedComponent) -> Tuple[List[str], str]:
    """Return pictures of each unit of the symbol, and of the footprint, as KiCad draws them."""
    cli = find_kicad_cli()
    made: Dict[str, List[str]] = {"symbol": [], "footprint": []}
    layers = ["--layers", "F.Cu,B.Cu,F.SilkS,F.CrtYd,Edge.Cuts"]
    if cli is None:
        return [], ""
    with tempfile.TemporaryDirectory(prefix="kiassist-svg-", ignore_cleanup_errors=True) as folder:
        target = Path(folder)
        sources = {"symbol": ("sym", target / "part.kicad_sym"), "footprint": ("fp", target / "part.pretty" / "part.kicad_mod")}
        try:
            (target / "part.pretty").mkdir()
            for asset in panel_assets(replace(part, model_paths=[]), target):
                command, source = sources[asset["type"]]
                text = base64.b64decode(asset["content"]).decode("utf-8")
                source.write_text(text if command == "sym" else _without_texts(text), encoding="utf-8")
                library, pictures = source if command == "sym" else source.parent, target / command
                pictures.mkdir()
                run_kicad_cli(cli.path, [
                    command, "export", "svg", *(layers if command == "fp" else []), "--output", str(pictures), str(library),
                ], timeout=30)
                files = sorted(pictures.glob("*.svg"), key=lambda file: reference_key(file.stem))
                made[asset["type"]] = [_svg(file.read_bytes()) for file in files]
        except (OSError, ValueError, KiCadError) as exc:
            logger.warning("No picture of %s: %s", part.name, exc)
    return made["symbol"], next(iter(made["footprint"]), "")


def _unit_numbers(symbol: SymbolDef) -> List[int]:
    """Return the numbers of the units that are placed one by one."""
    return sorted({unit.unit_number for unit in symbol.units} - {0}) or [1]  # 0 is what all of them share


def _missing_units(part: Part) -> List[int]:
    placed = {place.unit for place in part.places}
    return [unit for unit in range(1, part.unit_count + 1) if unit not in placed]


class PartCalls(DesignCalls):
    """The calls about finding a part and putting it into the open schematic."""

    _project_dir: Optional[str]
    _libraries_changed: Callable[[], None]

    def _start_part_calls(self) -> None:
        self._loaded: "OrderedDict[str, LoadedPart]" = OrderedDict()
        self._loaded_lock = threading.Lock()

    def _loaded_part(self, part_id: str) -> LoadedPart:
        with self._loaded_lock:
            found = self._loaded.get(part_id)
            if found is None:
                raise KiCadError("This part was looked at some time ago. Open it again.")
            self._loaded.move_to_end(part_id)
            return found

    # -------------------------------------------------------------- finding

    def describe_parts(self, references: Sequence[str]) -> Dict[str, Any]:
        """Say what is known for buying the parts of the design that are selected, and what to look for.

        ``part`` is ``None`` when they are of more than one kind.
        """
        path = self._design_path()
        if not path:
            return {"success": False, "error": _NO_SCHEMATIC}
        try:
            circuit = read_circuit(path)
        except KiCadError as exc:
            return {"success": False, "error": str(exc)}
        parts = [circuit.parts[reference] for reference in dict.fromkeys(references) if reference in circuit.parts]
        details = [buying_details(part) for part in parts]
        same = bool(details) and all(
            {**one, "references": []} == {**details[0], "references": []} for one in details
        )
        if not same:
            return {"success": True, "part": None}
        return {"success": True, "part": {**details[0], "references": [part.reference for part in parts]}}

    def load_part(self, mpn: str = "", lcsc: str = "") -> Dict[str, Any]:
        """Fetch symbol, footprint and 3D model of a part and show them.  Nothing is saved yet.

        Only the part number is sent, to Octopart, JLCPCB and EasyEDA.
        """
        def work(_path: str) -> Dict[str, Any]:
            from .importer.part_lookup import import_by_part

            def progress(stage: str) -> None:
                if is_cancelled():
                    raise Cancelled("Stopped by the user.")
                self._say(stage)

            folder: "tempfile.TemporaryDirectory[str]" = tempfile.TemporaryDirectory(
                prefix="kiassist-loaded-", ignore_cleanup_errors=True,
            )
            progress("Getting the part")
            result = import_by_part(mpn=mpn, lcsc=lcsc, output_dir=folder.name, on_progress=progress, partners=False)
            if not result.success or result.component is None:
                raise KiCadError(result.error or "This part was not found.")
            progress("Drawing it")
            loaded = LoadedPart(result.component, folder, result.warnings)
            shown = self._describe_loaded(loaded)
            with self._loaded_lock:
                self._loaded[loaded.id] = loaded
                while len(self._loaded) > _KEPT:
                    self._loaded.popitem(last=False)
            return {"part": shown}

        return self._job(work, needs_design=False)

    def _describe_loaded(self, loaded: LoadedPart) -> Dict[str, Any]:
        part, fields = loaded.part, loaded.part.fields
        symbols, footprint = _pictures(part)
        check = check_pins_and_pads(part.symbol_sexpr, part.footprint_sexpr) if part.symbol_sexpr and part.footprint_sexpr else None
        shown: Dict[str, Any] = {
            "id": loaded.id, "name": part.name, "prefix": (fields.reference or "U").rstrip("?"), "mpn": fields.mpn, "manufacturer": fields.manufacturer,
            "package": fields.package, "description": fields.description, "datasheet": fields.datasheet,
            "lcsc": fields.lcsc_pn, "has_symbol": bool(part.symbol_sexpr), "has_footprint": bool(part.footprint_sexpr),
            "has_model": any(Path(path).is_file() for path in part.model_paths),
            "symbol_pictures": symbols, "footprint_picture": footprint,
            "pins": len(symbol_pin_numbers(part.symbol_sexpr)) if part.symbol_sexpr else 0,
            "pads": len(footprint_pad_numbers(part.footprint_sexpr)) if part.footprint_sexpr else 0,
            "mismatch": check.error() if check else "",
            "warnings": [*loaded.warnings, *([check.warning()] if check and check.warning() else [])],
        }
        return {**shown, **self._place_in_project(part.name)}

    def _place_in_project(self, name: str) -> Dict[str, Any]:
        """Say into which library a part goes, and if one of its name is there."""
        if not self._project_dir:
            return {"library": "", "already_there": False}
        target = project_target(self._project_dir)
        return {"library": target.symbols.nickname if target.symbols else "", "already_there": look_up(name, target).symbol}

    # ------------------------------------------------------- KiCad's own panel

    def get_panel_part(self, part_id: str, use_existing: bool = False) -> Dict[str, Any]:
        """Return a part for KiCad's Remote Symbols panel, which saves it and puts it on the cursor.

        ``known`` are the ones that are in the schematic already, or ``None``
        when KiCad cannot be asked.

        Args:
            use_existing: The one that the project has, as it is there.
        """
        def work(path: str) -> Dict[str, Any]:
            if not self._project_dir:
                raise KiCadError(_NO_PROJECT)
            part = self._loaded_part(part_id).part
            if not part.symbol_sexpr:
                raise KiCadError(f"There is no symbol for {part.name}, so there is nothing to place.")
            name = look_up(part.name, project_target(self._project_dir)).name
            assets = panel_assets_of(name, self._project_dir) if use_existing else panel_assets(part, self._project_dir)
            lib_id = f"{panel_folders(self._project_dir).nickname}:{name}"
            try:
                known: Optional[List[str]] = [one["id"] for one in self._placed(path, lib_id)]
            except KiCadError:  # the panel works without KiCad's API
                known = None
            return {"assets": assets, "lib_id": lib_id, "known": known}

        return self._job(work)

    def panel_saved_part(self, part_id: str) -> Dict[str, Any]:
        """KiCad says that it saved a part: check that it is there, and let the searches find it."""
        try:
            part = self._loaded_part(part_id).part
            if not self._project_dir:
                raise KiCadError(_NO_PROJECT)
            folders = panel_folders(self._project_dir)
            target = replace(project_target(self._project_dir), symbols=folders.symbols, footprints=folders.footprints)
            if not look_up(part.name, target).symbol:
                raise KiCadError("KiCad saved the part, but not into this project. Another one may be open there.")
        except KiCadError as exc:
            return {"success": False, "error": str(exc)}
        self._libraries_changed()
        return {"success": True}

    def look_for_placed(self, lib_id: str, known: Sequence[str]) -> Dict[str, Any]:
        """Return the symbol that is in the open schematic since *known*, or ``None`` as long as there is none.

        ``busy`` means that KiCad does not answer, as long as a part hangs on
        its cursor.  When it answers again and there is none, the user put it
        back.
        """
        try:
            now = [one for one in self._placed(self._design_path(), lib_id) if one["id"] not in set(known)]
        except KiCadError as exc:
            logger.debug("Could not look for %s: %s", lib_id, exc)
            return {"success": True, "reference": None, "busy": True}
        return {"success": True, "reference": now[0]["reference"] if now else None, "busy": False}

    @staticmethod
    def _placed(path: str, lib_id: str) -> List[Dict[str, str]]:
        """Return the symbols of *lib_id* in the schematic that is open in KiCad."""
        from kipy.errors import KiCadError as KipyError

        if not path.endswith(".kicad_sch"):
            return []
        design = find_design(path)
        editor = editor_of(design)
        if editor is None:
            return []
        try:
            with open_document(editor.socket, design.root) as schematic:
                return [
                    {"id": symbol.id.value, "reference": symbol.reference} for symbol in schematic.get_symbols()
                    if str(symbol.definition.id) == lib_id
                ]
        except KipyError as exc:
            raise KiCadError(str(exc)) from exc

    # ------------------------------------------------------ saving and placing

    def save_loaded_part(
        self, part_id: str, replace_existing: bool = False, allow_pin_mismatch: bool = False,
    ) -> Dict[str, Any]:
        """Save a part into the project."""
        def work(_path: str) -> Dict[str, Any]:
            return self._save(self._loaded_part(part_id).part, replace_existing, allow_pin_mismatch)

        return self._job(work, needs_design=False)

    def _save(self, part: ImportedComponent, replace_existing: bool, allow_pin_mismatch: bool) -> Dict[str, Any]:
        if not self._project_dir:
            raise KiCadError(_NO_PROJECT)
        self._say("Saving it")
        how = "replace" if replace_existing else "add"
        # Saving writes the names of the libraries into the part.
        copy = replace(part, fields=replace(part.fields))
        saved = save_part(
            copy, project_target(self._project_dir), symbol=how, footprint=how, model=how, allow_pin_mismatch=allow_pin_mismatch,
        )
        self._libraries_changed()
        return {"lib_id": saved.symbol, "warnings": saved.warnings}

    def place_loaded_part(
        self, part_id: str, near: str = "", existing: str = "", allow_pin_mismatch: bool = False,
    ) -> Dict[str, Any]:
        """Save a part into the project and put it into the schematic.

        Args:
            near:     Reference of a part to put it next to.
            existing: What to do with one of the same name in the project:
                      ``"replace"`` it or ``"use"`` it.
        """
        def work(path: str) -> Dict[str, Any]:
            part = self._loaded_part(part_id).part
            if existing == "use":
                there = project_target(self._project_dir) if self._project_dir else None
                if there is None or there.symbols is None:
                    raise KiCadError(_NO_PROJECT)
                saved: Dict[str, Any] = {"lib_id": f"{there.symbols.nickname}:{look_up(part.name, there).name}", "warnings": []}
            else:
                saved = self._save(part, existing == "replace", allow_pin_mismatch)
            return {**self._place(path, saved["lib_id"], near), "warnings": saved["warnings"]}

        return self._job(work)

    def place_library_symbol(self, lib_id: str, near: str = "") -> Dict[str, Any]:
        """Put a symbol that KiCad's libraries have into the schematic."""
        return self._job(lambda path: self._place(path, lib_id, near))

    def _place(self, path: str, lib_id: str, near: str) -> Dict[str, Any]:
        if not path.endswith(".kicad_sch"):
            raise KiCadError(_NO_SCHEMATIC)
        self._say("Placing it")
        symbol = self._library_symbol(lib_id)
        units = _unit_numbers(symbol)
        prefix = next((prop.value for prop in symbol.properties if prop.key == "Reference"), "").rstrip("?") or "U"
        circuit = read_circuit(path)
        used = {number for name, number in map(reference_key, circuit.parts) if name == prefix}
        reference = f"{prefix}{next(number for number in range(1, len(used) + 2) if number not in used)}"
        near = near if near in circuit.parts else ""
        shown = find_open(find_design(path).root)
        where = {"near": near} if near else {"sheet": shown[1].sheet} if shown and shown[1].sheet else {}
        changes: List[Dict[str, Any]] = []
        for unit in units:
            # The other units go next to the first one.
            changes.append({
                "action": "add_symbol", "lib_id": lib_id, "unit": unit, "reference": reference,
                **({"near": reference} if changes else where),
            })
        return {"reference": reference, "near": near, **self._draft_and_place(path, changes)}

    def _library_symbol(self, lib_id: str) -> SymbolDef:
        library, _, name = lib_id.partition(":")
        path = LibraryDiscovery(project_dir=self._project_dir).resolve_symbol_library(library)
        try:
            symbol = SymbolLibrary.load(path).standalone(name) if path else None
        except (OSError, ValueError) as exc:
            raise KiCadError(f"The library {library} could not be read: {exc}") from exc
        if symbol is None:
            raise KiCadError(f"The symbol {lib_id} was not found.")
        return symbol

    def use_part_for(
        self, references: Sequence[str], mpn: str, manufacturer: str = "", lcsc: str = "", datasheet: str = "",
    ) -> Dict[str, Any]:
        """Write the number of a part into symbols that are in the schematic."""
        def work(path: str) -> Dict[str, Any]:
            circuit = read_circuit(path)
            changes = []
            for reference in dict.fromkeys(references):
                part = circuit.parts.get(reference)
                if part is None:
                    raise KiCadError(f"There is no part {reference} any more.")
                fields = {field_for(part, "mpn"): mpn, field_for(part, "manufacturer"): manufacturer, field_for(part, "lcsc"): lcsc}
                if datasheet and not part.datasheet:
                    fields["Datasheet"] = datasheet
                changes.append({
                    "action": "edit_symbol", "reference": reference, "fields": {name: text for name, text in fields.items() if text},
                })
            if not changes or not (mpn or lcsc):
                raise KiCadError("There is no part number to write.")
            return self._draft_and_place(path, changes)

        return self._job(work)

    def look_at_placed(self, reference: str) -> Dict[str, Any]:
        """Say what is left to do for a part that is in the schematic now."""
        def work(path: str) -> Dict[str, Any]:
            part = read_circuit(path).parts.get(reference)
            if part is None:
                raise KiCadError(f"There is no part {reference} any more.")
            open_pins = [pin.number for pin in part.pins if not pin.net and pin.kind != "no_connect"]
            return {
                "pins": len(part.pins), "open_pins": open_pins, "missing_units": _missing_units(part),
                "has_board": Path(path).with_suffix(".kicad_pcb").is_file(),
            }

        return self._job(work)

    def place_missing_units(self, reference: str) -> Dict[str, Any]:
        """Put the units of a part that are not in the schematic next to those that are."""
        def work(path: str) -> Dict[str, Any]:
            part = read_circuit(path).parts.get(reference)
            if part is None:
                raise KiCadError(f"There is no part {reference} any more.")
            self._say("Placing it")
            return self._draft_and_place(path, [
                {"action": "add_symbol", "lib_id": part.lib_id, "unit": unit, "reference": reference, "near": reference}
                for unit in _missing_units(part)
            ])

        return self._job(work)

    def _draft_and_place(self, path: str, changes: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Make changes that the user asked for by a button, so nobody has to allow them."""
        draft = drafts.make(path, changes)
        placed = drafts.place(draft.id)
        self.events.publish("draft", draft_id=draft.id)
        return {"draft_id": draft.id, "where": placed["where"]}
