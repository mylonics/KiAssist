"""What the windows ask about the open design: checks, supplies, parts, files to order, versions.

A part of :class:`~kiassist_utils.main.KiAssistAPI`, in a file of its own.  The
work is done in :mod:`.kicad`; here it is started, stopped and put into words.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Mapping, Optional, Tuple

from . import datasheets
from .cancellation import Cancelled, cancel_scope, current_event
from .design_review import DesignReview, ModelReview
from .kicad import editor as kicad_editor
from .kicad.bom import Bom, read_bom, to_csv
from .kicad.circuit import Circuit, read_circuit
from .kicad.design import find_design
from .kicad.fabrication import NotReady, PackageOptions, make_package
from .kicad.order_check import check_for_order, same_parts
from .kicad.part_search import Order, search_parts
from .kicad.power_tree import pinout, power_tree
from .kicad.requirements_check import Requirements
from .kicad.session import KiCadError
from .kicad.versions import compare, list_versions
from .tool_policy import Access, outside_read, review

if TYPE_CHECKING:
    from .events import EventHub

logger = logging.getLogger(__name__)

_NO_PROJECT = "Open a project with a schematic first."


def _for_window(bom: Bom) -> Dict[str, Any]:
    """Return a parts list with what its page needs to offer part numbers for the lines that have none."""
    shown = bom.to_dict()
    shown["missing_besides_numbers"] = bom.missing(numbers=False)
    for line, entry in zip(bom.lines, shown["lines"]):
        if line.twin:
            entry["twin"] = {name: getattr(line.twin, name) for name in ("references", "mpn", "manufacturer", "lcsc")}
    return shown


class DesignCalls:
    """The calls about the design of the open project."""

    events: "EventHub"
    _current_project_path: Optional[str]

    def _start_design_calls(self) -> None:
        self._design_review = DesignReview(self.events)
        self._job_lock = threading.Lock()
        #: What stops each job: the one that runs, and those that wait for it to stop.
        self._jobs: List[threading.Event] = []
        self._jobs_lock = threading.Lock()
        #: The parts list with prices, so that the order check knows the stock.
        self._priced_bom: Optional[Bom] = None

    def _forget_design(self) -> None:
        """Another project was opened."""
        self.cancel_design_job()
        self._priced_bom = None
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
                    if outside_read(name, arguments, Path(path).parent):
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
        """Return the parts and nets of the open project, for the chat: to click on, and to pick from."""
        path = self._design_path()
        if not path.endswith(".kicad_sch"):
            return {"success": True, "parts": [], "nets": []}
        try:
            circuit = read_circuit(path)
        except KiCadError as exc:
            return {"success": False, "error": str(exc), "parts": [], "nets": []}
        return {
            "success": True,
            "parts": [
                {"reference": part.reference, "value": part.value, "sheet": part.sheet, "pins": len(part.pins)}
                for part in circuit.parts.values()
            ],
            # KiCad makes up the others.
            "nets": [
                {"name": net, "pins": len(pins)} for net, pins in circuit.nets.items() if not net.startswith(("Net-(", "unconnected-("))
            ],
        }

    # ------------------------------------------------------------- slow work

    def _job(self, work: Callable[[str], Mapping[str, Any]], *, needs_design: bool = True) -> Dict[str, Any]:
        """Run *work* on the open design; one at a time, since each keeps KiCad busy.

        The event ``job`` says how it goes, and :meth:`cancel_design_job` stops it.
        Work that does not need a design gets ``""`` when none is open.
        """
        path = self._design_path()
        if needs_design and not path:
            return {"success": False, "error": _NO_PROJECT}
        cancel = threading.Event()
        with self._jobs_lock:
            if any(not other.is_set() for other in self._jobs):
                return {"success": False, "error": "KiAssist is still working on something else here. Stop it or wait."}
            self._jobs.append(cancel)
        try:
            # One that was told to stop may still wait for an answer from the network.
            with self._job_lock, cancel_scope(cancel):
                try:
                    if cancel.is_set():
                        raise Cancelled("Stopped by the user.")
                    return {"success": True, **work(path)}
                finally:
                    self._say("")
        except Cancelled:
            return {"success": False, "cancelled": True, "error": "Stopped."}
        except (KiCadError, OSError) as exc:
            return {"success": False, "error": str(exc)}
        finally:
            with self._jobs_lock:
                self._jobs.remove(cancel)

    def _say(self, stage: str) -> None:
        self.events.publish("job", stage=stage)

    def cancel_design_job(self) -> Dict[str, Any]:
        with self._jobs_lock:
            for job in self._jobs:
                job.set()
        return {"success": True}

    # ------------------------------------------- supplies, pins, requirements

    def get_power_tree(self) -> Dict[str, Any]:
        """Return what makes each supply and what hangs on it, and the parts whose pins can be shown."""
        def work(path: str) -> Dict[str, Any]:
            circuit = read_circuit(path)
            parts = [{"reference": part.reference, "value": part.value} for part in circuit.parts.values() if len(part.pins) > 2]
            return {"tree": power_tree(circuit).to_dict(), "parts": parts}

        return self._job(work)

    def get_pinout(self, reference: str) -> Dict[str, Any]:
        def work(path: str) -> Dict[str, Any]:
            circuit = read_circuit(path)
            if reference not in circuit.parts:
                raise KiCadError(f"There is no part {reference} any more.")
            return {"pins": pinout(circuit.parts[reference], circuit)}

        return self._job(work)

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

    # ------------------------------------------- parts list, order, versions

    def get_bom(self, boards: int = 1, prices: bool = False) -> Dict[str, Any]:
        """Return the parts to buy.

        Args:
            prices: Ask JLCPCB for stock and price.  Only part numbers are sent,
                    and value and size of resistors, capacitors and inductors
                    without one.
        """
        def work(path: str) -> Dict[str, Any]:
            bom = read_bom(path, boards, prices=prices, cancel=current_event(), progress=self._say)
            if prices and path == self._design_path():
                self._priced_bom = bom
            return {"bom": _for_window(bom)}

        return self._job(work)

    def find_parts(
        self, words: str, max_price: Optional[float] = None, quantity: int = 1, order: Order = "common",
    ) -> Dict[str, Any]:
        """Look for a part among those the user has and at JLCPCB, see :func:`~.kicad.part_search.search_parts`."""
        def work(path: str) -> Dict[str, Any]:
            found = search_parts(
                words, path, max_price=max_price, quantity=quantity, order=order, limit=12, progress=self._say,
            )
            return {"parts": found.to_dict()}

        return self._job(work, needs_design=False)

    def save_bom(self, boards: int = 1, style: str = "general") -> Dict[str, Any]:
        """Write the parts list as CSV next to the project, ``style`` as in :func:`~.kicad.bom.to_csv`."""
        def work(path: str) -> Dict[str, Any]:
            bom = read_bom(path, boards)
            if self._priced_bom and self._priced_bom.boards == boards and same_parts(self._priced_bom, bom):
                bom = self._priced_bom
            design = find_design(path)
            name = f"{design.root.stem}-parts{'-jlcpcb' if style == 'jlcpcb' else ''}.csv"
            target = design.folder / name
            target.write_text(to_csv(bom, style), encoding="utf-8-sig", newline="")  # Excel needs the mark
            return {"path": str(target)}

        return self._job(work)

    def check_order(self) -> Dict[str, Any]:
        """Return what stands in the way of ordering the board."""
        def work(path: str) -> Dict[str, Any]:
            self._say("Checking the board")
            return {"check": check_for_order(path, bom=self._priced_bom).to_dict()}

        return self._job(work)

    def make_order_files(
        self, accepted: Optional[Dict[str, str]] = None, jlcpcb: bool = False, drawing: bool = True, step: bool = True,
    ) -> Dict[str, Any]:
        """Make the files to order the board.

        Args:
            accepted: A reason for each thing in the way that the user accepts, by its id.
        """
        def work(path: str) -> Dict[str, Any]:
            self._say("Making the files")
            options = PackageOptions(accepted=accepted or {}, jlcpcb=jlcpcb, drawing=drawing, step=step, bom=self._priced_bom)
            try:
                return {"package": make_package(path, options=options).to_dict()}
            except NotReady as exc:
                return {"success": False, "error": "Something stands in the way.", "check": exc.gate.to_dict()}

        return self._job(work)

    def open_order_folder(self, folder: str) -> Dict[str, Any]:
        """Show a folder of the project in the file manager."""
        path = Path(folder).resolve()
        project = self._design_path()
        if not project or not path.is_dir() or not path.is_relative_to(Path(project).resolve().parent):
            return {"success": False, "error": "This folder is not there any more."}
        command = {"darwin": ["open", "-R"], "win32": ["explorer"]}.get(sys.platform, ["xdg-open"])
        try:
            subprocess.Popen([*command, str(path)])  # noqa: S603 - a folder, no program
        except OSError as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True}

    def list_design_versions(self) -> Dict[str, Any]:
        """Return the git commits that changed the design."""
        return self._job(lambda path: {"versions": [commit.to_dict() for commit in list_versions(path)]})

    def compare_design(self, against: str = "commit", checks: bool = True) -> Dict[str, Any]:
        """Return what changed since *against*: ``"saved"``, ``"commit"``, or the id of a commit."""
        def work(path: str) -> Dict[str, Any]:
            self._say("Comparing")
            return {"comparison": compare(path, against, checks=checks).to_dict(pictures=True)}

        return self._job(work)
