"""Things to do with KiCad other than editing a design."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import session
from .changeset import is_schematic, sheet_key
from .circuit import read_circuit, short_net_name
from .cli import MIN_API_VERSION, find_kicad_cli
from .design import editor_of, find_design
from .pictures import reference_of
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


def read_nets(path: str) -> Optional[Dict[str, List[str]]]:
    """Return every net of a schematic with its pins, or ``None`` without KiCad 11."""
    if find_kicad_cli(MIN_API_VERSION) is None:
        return None
    circuit = read_circuit(path)
    return {net: [f"{pin.part}:{pin.number}" for pin in circuit.nets[net]] for net in sorted(circuit.nets)}


def show(path: str, references: Sequence[str] = (), ids: Sequence[str] = (), nets: Sequence[str] = ()) -> Dict[str, Any]:
    """Select items in the open KiCad and bring them into view."""
    from kipy.errors import KiCadError as KipyError

    if any(isinstance(names, str) for names in (references, ids, nets)) or not (references or ids or nets):
        raise KiCadError("Give a list of references, of nets, or of ids.")
    design = find_design(path)
    editor = editor_of(design)
    if editor is None:
        raise KiCadError(f"{design.root.name} is not open in KiCad.")
    asked = [*references, *nets, *ids]
    try:
        with open_document(editor.socket, design.root) as document:
            view, where, items, seen = find_items(document, set(references), set(ids), nets)
            if not items:
                raise KiCadError(f"{design.root.name} has none of these: {', '.join(asked)}.")
            view.focus_on_items(items)  # first: changing the sheet drops the selection
            view.clear_selection()
            view.add_to_selection(items)
    except KipyError as exc:
        raise KiCadError(f"KiCad could not show this: {getattr(exc, 'raw_message', '') or exc}") from exc
    result: Dict[str, Any] = {"shown": [name for name in asked if name in seen]}
    if where:
        result["sheet"] = where
    if missing := [name for name in asked if name not in seen]:
        result["not_shown"] = missing
        result["note"] = "KiCad shows one sheet at a time." if where else "These are not on the board."
    return result


def find_items(document: Any, references: Set[str], ids: Set[str], nets: Sequence[str]) -> Tuple[Any, str, List[Any], Set[str]]:
    """Find items of an open design.

    Returns the document or sheet they are on, the name of the sheet, the
    items, and what was found of all that was asked for.  An editor shows one
    sheet at a time, so only items of the first sheet with any are returned.
    """
    wanted = {short_net_name(net): net for net in nets}

    def matching(items: Iterable[Any], nets_of: Callable[[Any], Iterable[str]]) -> Tuple[List[Any], Set[str]]:
        found, seen = [], set()
        for item in items:
            names = {item.id.value, reference_of(item)} & (ids | references)
            names |= {wanted[name] for net in nets_of(item) if (name := short_net_name(net)) in wanted}
            if names:
                found.append(item)
                seen |= names
        return found, seen

    if not is_schematic(document):
        def nets_on_board(item: Any) -> List[str]:
            if type(item).__name__ == "FootprintInstance":
                return []  # its pads and the tracks say where a net is
            return [item.net.name] if getattr(item, "net", None) else []

        return (document, "", *matching(document.get_items(), nets_on_board))

    on_sheets: Dict[str, Dict[str, str]] = {}
    for net in document.get_netlist() if wanted else ():
        if short_net_name(net.name) in wanted:
            for part in net.sheets:
                on_sheets.setdefault(sheet_key(part.path), {}).update({item.value: net.name for item in part.items})
    for sheet in document.iter_sheets():
        view, on_sheet = document.for_sheet(sheet), on_sheets.get(sheet_key(sheet), {})
        items = view.get_items()
        found, seen = matching(items, lambda item: [on_sheet[item.id.value]] if item.id.value in on_sheet else [])
        # Pins can touch without a wire.  Then the parts say where the net is.
        if left := {pin: net for pin, net in on_sheet.items() if wanted[short_net_name(net)] not in seen}:
            touching, more = matching(items, lambda item: [
                left[pin.id.value] for pin in getattr(getattr(item, "definition", None), "pins", ()) if pin.id.value in left
            ])
            known = {item.id.value for item in found}
            found += [item for item in touching if item.id.value not in known]
            seen |= more
        if found:
            return view, sheet.path.path_human_readable or "/", found, seen
    return document, "/", [], set()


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
