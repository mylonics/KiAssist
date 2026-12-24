"""What the windows ask about the open design: its check and requirements, its parts and nets.

A part of :class:`~kiassist_utils.main.KiAssistAPI`, in a file of its own.  The
work is done in :mod:`.kicad`; here it is started, stopped and put into words.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from . import datasheets
from .design_review import DesignReview, ModelReview
from .kicad import editor as kicad_editor
from .kicad.circuit import Circuit, read_circuit
from .kicad.design import find_design
from .kicad.requirements_check import Requirements
from .kicad.session import KiCadError
from .tool_policy import Access, review

if TYPE_CHECKING:
    from .events import EventHub

logger = logging.getLogger(__name__)

_NO_PROJECT = "Open a project with a schematic first."


class DesignCalls:
    """The calls about the design of the open project."""

    events: "EventHub"
    _current_project_path: Optional[str]

    def _start_design_calls(self) -> None:
        self._design_review = DesignReview(self.events)
    def _forget_design(self) -> None:
        """Another project was opened."""
        self._design_review.reset()

    def _design_files(self) -> List[str]:
        """Return the schematic and board of the open project, those that exist."""
        if not self._current_project_path:
            return []
        path = Path(self._current_project_path)
        project = path if path.is_file() else next(iter(sorted(path.glob("*.kicad_pro"))), None)
        files = [project.with_suffix(suffix) for suffix in (".kicad_sch", ".kicad_pcb")] if project else []
        return [str(file) for file in files if file.is_file()]

    def start_review(self, with_model: bool = False) -> Dict[str, Any]:
        """Check the open project.  The event ``review`` tells how it goes.

        Args:
            with_model: Also let the chosen model look at it, which takes a few
                        minutes and costs tokens.
        """
        path = self._design_path()
        if not path:
            return {"success": False, "error": _NO_PROJECT}
        look = None
        if with_model:
            provider_name, model = self.current_provider_name, self.current_model
            try:
                provider = self._get_or_create_provider(None)
            except Exception as exc:  # noqa: BLE001 - says what is not set up
                return {"success": False, "error": str(exc)}
            if provider is None or not provider.supports_tool_calling():
                return {"success": False, "error": "Choose a model that can use tools to let it review the design."}

            def look(circuit: Circuit, cancel: threading.Event, notes: str) -> ModelReview:
                async def run_tool(name: str, arguments: Dict[str, Any]) -> Tuple[str, bool]:
                    # Nobody is there to ask, as the chat does.
                    if name == "datasheet_read" and datasheets.outside_file(arguments.get("source"), Path(path).parent):
                        return "A review only reads files of the project.", True
                    if review(name, arguments).each_time:
                        return "A review only loads datasheets from makers and distributors.", True
                    return await self._tool_runner.run(
                        self._execute_mcp_tool, name, self._in_project(arguments), Access.READ, cancel,
                    )

                return ModelReview(
                    provider, circuit, self._get_tool_list(), run_tool, self._datasheet_page, cancel,
                    f"The schematic is {path}. {notes}",
                )

            started = self._design_review.start(path, look, self._async_loop, f"{provider_name}: {model}")
        else:
            started = self._design_review.start(path)
        return {"success": True} if started else {"success": False, "error": "A review is running already."}

    def _in_project(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """Return *arguments* of the reviewer with every path that is outside the project replaced by the project's."""
        schematic = self._design_path()
        folder = Path(schematic).resolve().parent
        return {
            name: schematic if name in ("path", "project_path") and not Path(str(value)).resolve().is_relative_to(folder) else value
            for name, value in arguments.items()
        }

    def _datasheet_page(self, source: str, page: int) -> str:
        path = self._design_path()
        if datasheets.outside_file(source, Path(path).parent):
            raise KiCadError("A review only reads files of the project.")
        sheet = datasheets.find_datasheet(source, path)
        return " ".join(shown["text"] for shown in datasheets.read_pages(sheet, page)["pages"])

    def _design_path(self) -> str:
        """Return the schematic of the open project, else its board, else ``""``."""
        return next(iter(self._design_files()), "")

    def cancel_review(self) -> Dict[str, Any]:
        self._design_review.cancel()
        return {"success": True}

    def get_review(self) -> Dict[str, Any]:
        """Return the last review, and if the design changed since."""
        return {"success": True, "review": self._design_review.snapshot(), "outdated": self._design_review.is_outdated()}

    def dismiss_finding(self, finding_id: str, reason: str = "") -> Dict[str, Any]:
        """Put a finding aside.  The project remembers it, with the reason."""
        found = self._design_review.dismiss(finding_id, reason)
        return {"success": True} if found else {"success": False, "error": "This finding is not there any more."}

    def restore_finding(self, finding_id: str) -> Dict[str, Any]:
        self._design_review.restore(finding_id)
        return {"success": True}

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

    # ------------------------------------------------------- requirements

    def get_requirements(self) -> Dict[str, Any]:
        """Return what every draft is checked against."""
        path = self._design_path()
        if not path:
            return {"success": True, "requirements": []}
        try:
            kept = Requirements(find_design(path).folder).load()
        except KiCadError as exc:
            return {"success": False, "error": str(exc), "requirements": []}
        return {"success": True, "requirements": [{"id": one.id, "text": one.text} for one in kept]}

    def remove_requirement(self, requirement_id: str) -> Dict[str, Any]:
        path = self._design_path()
        if not path:
            return {"success": False, "error": _NO_PROJECT}
        try:
            Requirements(find_design(path).folder).remove(requirement_id)
        except KiCadError as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True}
