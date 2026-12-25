"""What the dock's page "Parts" asks: a part with its pictures, putting it into the schematic, and what is open then.

A part of :class:`~kiassist_utils.main.KiAssistAPI`, in a file of its own.  A
part gets into the schematic in one of two ways:

* The page is KiCad's own Remote Symbols panel.  Then KiCad saves what
  :meth:`PartCalls.get_panel_part` returns and puts it on the cursor.
* Anywhere else, and for parts that KiCad's libraries have, KiAssist saves the
  part and places it next to what is selected.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .importer.loaded_part import LoadedPart, library_symbol
from .importer.part_library import look_up, panel_assets, panel_assets_of, panel_folders, project_target
from .kicad.bom import buying_details, field_for
from .kicad.circuit import Part, read_circuit, reference_key
from .kicad.design import editor_of, find_design
from .kicad.drafts import drafts
from .kicad.session import KiCadError, find_open, open_document
from .kicad_parser.symbol_lib import SymbolDef
from .loading_api import NO_PROJECT, LoadingCalls, PartExists

logger = logging.getLogger(__name__)

_NO_SCHEMATIC = "Open a project with a schematic first."


def _unit_numbers(symbol: SymbolDef) -> List[int]:
    """Return the numbers of the units that are placed one by one."""
    return sorted({unit.unit_number for unit in symbol.units} - {0}) or [1]  # 0 is what all of them share


def _missing_units(part: Part) -> List[int]:
    placed = {place.unit for place in part.places}
    return [unit for unit in range(1, part.unit_count + 1) if unit not in placed]


class PartCalls(LoadingCalls):
    """The calls about finding a part for the design and putting it into the open schematic."""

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
                raise KiCadError(NO_PROJECT)
            part = self._loaded_part(part_id).component()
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
            part = self._loaded_part(part_id)
            if not self._project_dir:
                raise KiCadError(NO_PROJECT)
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

    # ----------------------------------------------------------------- placing

    def place_loaded_part(
        self, part_id: str, near: str = "", target: str = "", existing: str = "", allow_pin_mismatch: bool = False,
    ) -> Dict[str, Any]:
        """Save a part and put it into the schematic.

        Args:
            near:     Reference of a part to put it next to.
            target:   The library to save it into, see :meth:`_target`, or
                      ``"keep"`` to take it from the library where it is.
            existing: What to do with one of the same name in the library, see
                      :meth:`save_loaded_part`.
        """
        def work(path: str) -> Dict[str, Any]:
            loaded = self._loaded_part(part_id)
            if not loaded.symbol:
                raise KiCadError(f"There is no symbol for {loaded.name}, so there is nothing to place.")
            if target == "keep":
                return {**self._place(path, loaded.symbol.link, near, **self._as_shown(loaded)), "warnings": []}
            try:
                saved = self._save(loaded, target, existing, allow_pin_mismatch)
            except PartExists as exc:
                return {"success": False, "error": str(exc), "comparison": exc.comparison.to_dict()}
            return {**self._place(path, saved["lib_id"], near), "warnings": saved["warnings"]}

        return self._job(work)

    def _as_shown(self, loaded: LoadedPart) -> Dict[str, Any]:
        """Return what a symbol gets on the sheet that it does not have in its library."""
        if not loaded.can_keep:
            raise KiCadError(f"KiCad’s libraries do not have all of {loaded.name}. Choose where to save it.")
        _, symbol = library_symbol(loaded.symbol.link, self._discovery())
        there = {prop.key: prop.value for prop in symbol.properties}
        new = {
            prop["name"]: prop["value"] for prop in loaded.component().fields.to_kicad_properties()
            if prop["name"] != "Reference" and prop["value"] not in ("~", there.get(prop["name"], ""))
        }
        own = {key.lower(): new.pop(key) for key in ("Value", "Footprint") if key in new}
        return {**own, **({"fields": new} if new else {})}

    def place_library_symbol(self, lib_id: str, near: str = "") -> Dict[str, Any]:
        """Put a symbol that KiCad's libraries have into the schematic."""
        return self._job(lambda path: self._place(path, lib_id, near))

    def _place(self, path: str, lib_id: str, near: str, **shown_as: Any) -> Dict[str, Any]:
        """Put a symbol into the schematic.

        Args:
            shown_as: Its ``value``, ``footprint`` and ``fields`` when they are other ones than in the library.
        """
        if not path.endswith(".kicad_sch"):
            raise KiCadError(_NO_SCHEMATIC)
        self._say("Placing it")
        _, symbol = library_symbol(lib_id, self._discovery())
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
                "action": "add_symbol", "lib_id": lib_id, "unit": unit, "reference": reference, **shown_as,
                **({"near": reference} if changes else where),
            })
        return {"lib_id": lib_id, "reference": reference, "near": near, **self._draft_and_place(path, changes)}

    def use_part_for(
        self, references: Sequence[str], mpn: str, manufacturer: str = "", lcsc: str = "", datasheet: str = "",
    ) -> Dict[str, Any]:
        """Write the number of a part into symbols that are in the schematic."""
        return self.use_parts([{
            "references": references, "mpn": mpn, "manufacturer": manufacturer, "lcsc": lcsc, "datasheet": datasheet,
        }])

    def use_parts(self, choices: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        """Write the numbers of several parts into the schematic, as one change that one Undo takes back.

        Args:
            choices: For each part its ``mpn``, ``manufacturer``, ``lcsc`` and ``datasheet`` as far as they are known, and
                     the ``references`` that get them.
        """
        def work(path: str) -> Dict[str, Any]:
            circuit = read_circuit(path)
            changes = []
            for choice in choices:
                mpn, lcsc = choice.get("mpn", ""), choice.get("lcsc", "")
                if not (mpn or lcsc):
                    raise KiCadError("There is no part number to write.")
                for reference in dict.fromkeys(choice["references"]):
                    part = circuit.parts.get(reference)
                    if part is None:
                        raise KiCadError(f"There is no part {reference} any more.")
                    fields = {
                        field_for(part, "mpn"): mpn, field_for(part, "manufacturer"): choice.get("manufacturer", ""),
                        field_for(part, "lcsc"): lcsc,
                    }
                    if not part.datasheet:
                        fields["Datasheet"] = choice.get("datasheet", "")
                    changes.append({
                        "action": "edit_symbol", "reference": reference,
                        "fields": {name: text for name, text in fields.items() if text},
                    })
            if not changes:
                raise KiCadError("There is no part to write a number into.")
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
