"""Things to do with KiCad other than editing a design."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import session
from .changeset import is_schematic
from .cli import MIN_API_VERSION, find_kicad_cli
from .design import Files, editor_of, find_design, read_current, read_saved, write_copy
from .schematic_edits import pin_nets, reference_key
from .session import ENABLE_API_HINT, KiCadError, open_document, windowless


def status() -> Dict[str, Any]:
    """Say which KiCad is installed and what is open in it."""
    cli = find_kicad_cli()
    editors = session.running_editors()
    found: Dict[str, Any] = {
        "kicad_version": cli.version_text if cli else "",
        "can_edit": bool(cli and cli.supports_api),
        "open": [
            {"file": str(document.path), "kind": document.kind, "unsaved_changes": document.modified, "sheet": document.sheet}
            for editor in editors for document in editor.documents
        ],
    }
    if not found["can_edit"]:
        found["note"] = "KiAssist needs KiCad 11 or newer to edit a design."
    elif any(editor.busy for editor in editors):
        found["note"] = "KiCad is waiting for a dialog. Nothing works until the user closes it."
    elif not found["open"]:
        found["note"] = f"No design is open in a KiCad that answers. If one is open: {ENABLE_API_HINT}"
    return found


#: The design last asked for, since questions about one design come in a row.
_last_nets: Optional[Tuple[Path, Files, Dict[str, List[str]]]] = None


def read_nets(path: str) -> Optional[Dict[str, List[str]]]:
    """Return every net of a schematic with its pins, or ``None`` without KiCad 11."""
    if find_kicad_cli(MIN_API_VERSION) is None:
        return None
    design = find_design(path)
    try:
        files = read_current(design)
    except KiCadError:  # open in a KiCad that does not answer
        files = read_saved(design)
    global _last_nets
    if _last_nets and _last_nets[:2] == (design.root, files):
        return _last_nets[2]
    with tempfile.TemporaryDirectory(prefix="kiassist-nets-", ignore_cleanup_errors=True) as folder:
        with windowless(write_copy(design, files, Path(folder).resolve())) as kicad:
            pins = pin_nets(kicad.get_schematic())
    nets: Dict[str, List[str]] = {}
    for (reference, pin), net in sorted(pins.items(), key=lambda entry: (*reference_key(entry[0][0]), reference_key(entry[0][1]))):
        if not reference.startswith("#") and not net.startswith("unconnected-("):
            nets.setdefault(net, []).append(f"{reference}:{pin}")
    _last_nets = (design.root, files, dict(sorted(nets.items())))
    return _last_nets[2]


def show(path: str, references: Sequence[str] = (), ids: Sequence[str] = ()) -> Dict[str, Any]:
    """Select items in the open KiCad and bring them into view."""
    from kipy.errors import KiCadError as KipyError

    if isinstance(references, str) or isinstance(ids, str) or not (references or ids):
        raise KiCadError("Give a list of references, or of ids.")
    design = find_design(path)
    editor = editor_of(design)
    if editor is None:
        raise KiCadError(f"{design.root.name} is not open in KiCad.")
    wanted = set(ids)
    try:
        with open_document(editor.socket, design.root) as document:
            if not is_schematic(document):
                items = [
                    item for item in document.get_items() if item.id.value in wanted or _reference(item) in references
                ]
                view, where = document, ""
            else:
                view, items, where = None, [], ""
                for sheet in document.iter_sheets():
                    candidate = document.for_sheet(sheet)
                    items = [
                        item for item in candidate.get_items()
                        if item.id.value in wanted or _reference(item) in references
                    ]
                    if items:  # an editor shows one sheet at a time
                        view, where = candidate, sheet.path.path_human_readable or "/"
                        break
            if not items:
                raise KiCadError(f"{design.root.name} has none of these: {', '.join([*references, *ids])}.")
            view.focus_on_items(items)  # first: changing the sheet drops the selection
            view.clear_selection()
            view.add_to_selection(items)
    except KipyError as exc:
        raise KiCadError(f"KiCad could not show this: {getattr(exc, 'raw_message', '') or exc}") from exc
    seen = {item.id.value for item in items} | {_reference(item) for item in items}
    result: Dict[str, Any] = {"shown": [name for name in (*references, *ids) if name in seen]}
    if where:
        result["sheet"] = where
    if missing := [name for name in (*references, *ids) if name not in seen]:
        result["not_shown"] = missing
        result["note"] = "KiCad shows one sheet at a time." if where else "These are not on the board."
    return result


def _reference(item: Any) -> str:
    if type(item).__name__ == "FootprintInstance":
        return item.reference_field.text.value
    return getattr(item, "reference", "")


def create_project(folder: Path, name: str) -> List[Path]:
    """Let KiCad make a project with an empty schematic and board.

    Returns the paths of the project, the schematic and the board.
    """
    from kipy.errors import KiCadError as KipyError
    from kipy.proto.common.types import DocumentType

    paths = [folder / (name + suffix) for suffix in (".kicad_pro", ".kicad_sch", ".kicad_pcb")]
    if taken := next((path for path in paths if path.exists()), None):
        raise KiCadError(f"{taken} already exists.")
    with windowless() as kicad:
        folder.mkdir(parents=True, exist_ok=True)
        try:
            kicad.create_document(str(paths[1]), DocumentType.DOCTYPE_SCHEMATIC)
            kicad.get_schematic().save()
            kicad.create_document(str(paths[2]), DocumentType.DOCTYPE_PCB)
            kicad.get_board().save()
        except KipyError as exc:
            raise KiCadError(f"KiCad could not create the project: {getattr(exc, 'raw_message', '') or exc}") from exc
    return paths
