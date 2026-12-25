"""What the windows ask about the board: what it has to get from the schematic, and other footprints for a part.

A part of :class:`~kiassist_utils.main.KiAssistAPI`, in a file of its own.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

from .importer.library_index import current_index
from .importer.loaded_part import library_footprint
from .kicad.board_edits import SYNC
from .kicad.board_sync import compare_with_schematic, other_footprints, pads_of
from .kicad.circuit import read_circuit
from .kicad.design import current_board, editor_of, find_design
from .kicad.drafts import Draft, drafts
from .kicad.session import KiCadError
from .kicad_parser.pcb import PCBBoard
from .loading_api import LoadingCalls, footprint_picture

_NO_BOARD = "This project has no board yet. Open its .kicad_pcb file in KiCad once, then try again."
_BOTH = "KiCad can only update the open board when the schematic is open too. Open both from KiCad's project window."


class BoardCalls(LoadingCalls):
    """The calls about the board of the open project."""

    def _both(self) -> Tuple[str, str]:
        """Return the schematic and the board of the open project."""
        files = {Path(file).suffix: file for file in self._design_files()}
        if ".kicad_sch" not in files:
            raise KiCadError("Open a project with a schematic first.")
        if ".kicad_pcb" not in files:
            raise KiCadError(_NO_BOARD)
        return files[".kicad_sch"], files[".kicad_pcb"]

    def compare_board(self) -> Dict[str, Any]:
        """Say which parts of the schematic the board does not have yet, or not as they are there."""
        try:
            schematic, board = self._both()
            found = compare_with_schematic(read_circuit(schematic), PCBBoard.load(current_board(board)))
        except (KiCadError, OSError, ValueError) as exc:
            return {"success": False, "error": str(exc), "has_board": len(self._design_files()) > 1}
        return {"success": True, "has_board": True, "difference": found.to_dict()}

    def draft_board_update(self, delete_extra: bool = False) -> Dict[str, Any]:
        """Work out on a copy what KiCad's update from the schematic does to the board.

        Args:
            delete_extra: Also remove the parts that are not in the schematic.
        """
        def work(_path: str) -> Dict[str, Any]:
            _, board = self._both()
            self._say("Updating a copy of the board")
            return _shown(drafts.make(board, [{"action": SYNC, "delete_extra": bool(delete_extra)}]))

        return self._job(work)

    def place_draft(self, draft_id: str) -> Dict[str, Any]:
        """Put a draft into the design that the user has seen and wants."""
        def work(_path: str) -> Dict[str, Any]:
            self._say("Placing it")
            placed = drafts.place(draft_id)
            self.events.publish("draft", draft_id=draft_id)
            return {"draft_id": draft_id, "where": placed["where"]}

        return self._job(work)

    # --------------------------------------------------- other footprints

    def find_other_footprints(self, references: Sequence[str], words: str = "") -> Dict[str, Any]:
        """Return footprints that parts on the board could have instead of their own.

        The parts have the same footprint now, and the others have the same
        pads.  *words* are looked for in all libraries.
        """
        try:
            schematic, _ = self._both()
            parts = read_circuit(schematic).parts
            now = {}
            for reference in references:
                if reference not in parts:
                    raise KiCadError(f"There is no part {reference} in the schematic.")
                if not parts[reference].footprint:
                    raise KiCadError(f"{reference} has no footprint yet. Choose one in the schematic first.")
                now.setdefault(parts[reference].footprint, reference)
            if len(now) != 1:
                one, other = [*now.values(), "", ""][:2]
                raise KiCadError(f"{one} and {other} have different footprints. Select parts with the same one." if now else "Select a part first.")
            [footprint] = now
            current = library_footprint(footprint, self._discovery(), self._project_dir)
            found = other_footprints(footprint, pads_of(current.text), current_index(self._project_dir), words)
        except KiCadError as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, "references": list(references), "footprint": footprint, "found": found}

    def draw_library_footprint(self, link: str) -> Dict[str, Any]:
        """Return a picture of a footprint of the libraries."""
        try:
            footprint = library_footprint(link, self._discovery(), self._project_dir)
            return {"success": True, "picture": footprint_picture(footprint.text)}
        except KiCadError as exc:
            return {"success": False, "error": str(exc)}

    def draft_other_footprint(self, references: Sequence[str], link: str) -> Dict[str, Any]:
        """Work out how the board looks with another footprint for some parts.

        The schematic says which footprint a part has.  So it is changed there,
        and the board is updated from it; what else the update does is in the
        draft as well.
        """
        def work(_path: str) -> Dict[str, Any]:
            schematic, board = self._both()
            self._say("Trying it on a copy of the board")
            change = drafts.make(schematic, _new_footprint(references, link))
            update = drafts.make(board, [{"action": SYNC}], source=change.after)
            return {**_shown(update), "schematic_draft": change.id}

        return self._job(work)

    def place_other_footprint(self, schematic_draft: str) -> Dict[str, Any]:
        """Put another footprint into the schematic, and update the board from it."""
        def work(_path: str) -> Dict[str, Any]:
            _, board = self._both()
            editor = editor_of(find_design(board))
            if editor and {document.kind for document in editor.documents} != {"schematic", "board"}:
                raise KiCadError(_BOTH)
            self._say("Changing the schematic")
            drafts.place(schematic_draft)
            self.events.publish("draft", draft_id=schematic_draft)
            self._say("Updating the board")
            update = drafts.make(board, [{"action": SYNC}])
            placed = drafts.place(update.id)
            self.events.publish("draft", draft_id=update.id)
            return {"draft_id": update.id, "where": placed["where"]}

        return self._job(work)


def _new_footprint(references: Sequence[str], link: str) -> List[Dict[str, Any]]:
    return [{"action": "edit_symbol", "reference": reference, "footprint": link} for reference in dict.fromkeys(references)]


def _shown(draft: Draft) -> Dict[str, Any]:
    return {"draft": draft.to_dict(pictures=True)}
