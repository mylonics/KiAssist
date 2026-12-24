"""What the windows ask about the open design: its parts and nets, and showing them in KiCad.

A part of :class:`~kiassist_utils.main.KiAssistAPI`, in a file of its own.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from .kicad import editor as kicad_editor
from .kicad.circuit import read_circuit
from .kicad.session import KiCadError


class DesignCalls:
    """The calls about the design of the open project."""

    _current_project_path: Optional[str]

    def _design_files(self) -> List[str]:
        """Return the schematic and board of the open project, those that exist."""
        if not self._current_project_path:
            return []
        path = Path(self._current_project_path)
        project = path if path.is_file() else next(iter(sorted(path.glob("*.kicad_pro"))), None)
        files = [project.with_suffix(suffix) for suffix in (".kicad_sch", ".kicad_pcb")] if project else []
        return [str(file) for file in files if file.is_file()]

    def _design_path(self) -> str:
        """Return the schematic of the open project, else its board, else ``""``."""
        return next(iter(self._design_files()), "")

    def show_in_kicad(
        self, references: Optional[List[str]] = None, nets: Optional[List[str]] = None,
        ids: Optional[List[str]] = None, board: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Select parts, nets or other items in the KiCad that has the project open.

        Args:
            board: Only look on the board, or only in the schematic.  By
                   default in the schematic first, if it is open.
        """
        error = "Open a project first."
        for path in self._design_files():
            if board is not None and path.endswith(".kicad_pcb") != board:
                continue
            try:
                return {"success": True, **kicad_editor.show(path, references or (), ids or (), nets or ())}
            except KiCadError as exc:
                error = str(exc)
        return {"success": False, "error": error}

    def get_design_names(self) -> Dict[str, Any]:
        """Return the references and nets of the open project, to make them clickable in the chat."""
        path = self._design_path()
        if not path.endswith(".kicad_sch"):
            return {"success": True, "references": [], "nets": []}
        try:
            circuit = read_circuit(path)
        except KiCadError as exc:
            return {"success": False, "error": str(exc), "references": [], "nets": []}
        return {
            "success": True, "references": list(circuit.parts),
            "nets": [net for net in circuit.nets if not net.startswith("Net-(")],
        }
