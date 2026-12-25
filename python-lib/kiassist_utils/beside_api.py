"""What the user opens beside the chat: a page of a datasheet, or the curves of a simulation."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, Optional

from . import datasheets, simulations
from .kicad.session import KiCadError


class BesideCalls:
    """The calls of the panel beside the chat.  A step of a reply names what it can show, see :func:`.tool_texts.shows`."""

    _project_folder: Callable[[], Optional[Path]]

    def get_datasheet_page(self, datasheet_id: str, page: int = 1, question: str = "") -> Dict[str, Any]:
        """Draw a page of a datasheet that the assistant read.

        Args:
            datasheet_id: Only one that was read before; no file or address.
            page:         Counts from the first page of the file.
            question:     What the assistant looked for.  What it found on this page is marked.
        """
        try:
            sheet = datasheets.kept(str(datasheet_id), self._project_folder())
            number = min(max(int(page), 1), sheet.pages)
            picture = datasheets.page_view(sheet, number, str(question or "")).to_dict()
        except (KiCadError, OSError, ValueError) as exc:
            return {"success": False, "error": str(exc)}
        address = sheet.source if sheet.source.startswith(("http://", "https://")) else ""
        return {
            "success": True, "id": sheet.id, "title": sheet.title, "address": address, "page": number, "pages": sheet.pages,
            "picture": picture,
        }

    def get_simulation(self, simulation_id: str) -> Dict[str, Any]:
        """Return the curves of a simulation, and what was assumed for it."""
        try:
            return {"success": True, "simulation": simulations.get(str(simulation_id))}
        except KiCadError as exc:
            return {"success": False, "error": str(exc)}
