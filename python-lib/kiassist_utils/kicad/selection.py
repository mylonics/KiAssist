"""What the user has selected in KiCad."""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Tuple

from .session import KiCadError, OpenDocument, open_document, running_editors

#: Selected items that are listed one by one.  The rest is only counted.
MAX_ITEMS = 30

#: How the classes of the KiCad API are called for the user.
_KINDS = {
    "SchematicSymbolInstance": "symbol", "SheetSymbol": "sheet", "SchematicLine": "wire",
    "Junction": "junction", "NoConnectMarker": "no-connect", "BusEntry": "bus entry",
    "LocalLabel": "label", "GlobalLabel": "global label", "HierarchicalLabel": "hierarchical label",
    "DirectiveLabel": "directive label", "SchematicText": "text", "SchematicTextBox": "text box",
    "FootprintInstance": "footprint", "Track": "track", "ArcTrack": "track", "Via": "via",
    "Zone": "zone", "Pad": "pad", "Net": "net",
}


def _text(value: Any) -> str:
    """Return the text of a field, label or plain string."""
    for _ in range(3):
        if isinstance(value, str):
            return value
        value = getattr(value, "value", None) or getattr(value, "text", None) or ""
    return ""


def _describe(item: Any) -> Dict[str, str]:
    name = type(item).__name__
    entry = {"kind": _KINDS.get(name, "item"), "id": item.id.value}
    if name == "FootprintInstance":
        entry["reference"] = _text(item.reference_field)
        entry["value"] = _text(item.value_field)
    elif name == "SchematicSymbolInstance":
        entry["reference"] = item.reference
        entry["value"] = _text(getattr(item, "value", ""))
    elif name == "SheetSymbol":
        entry["name"] = _text(getattr(item, "name", ""))
    elif "Label" in name:
        entry["name"] = _text(getattr(item, "text", ""))
    elif net := getattr(getattr(item, "net", None), "name", ""):
        entry["name"] = net
    return {key: value for key, value in entry.items() if value}


def _items(socket: str, document: OpenDocument) -> List[Dict[str, str]]:
    with open_document(socket, document.path) as design:
        # A selected symbol brings its fields along; they say nothing new.
        found = [_describe(item) for item in design.get_selection()]
    return [entry for entry in found if entry["kind"] != "item"] or found


def look() -> Dict[str, Any]:
    """Return the designs that are open in KiCad, and what is selected there.

    ``selection`` is ``None`` when nothing is.  KiCad does not say which of its
    windows is in front, so a selection in a schematic counts before one on a
    board.
    """
    from kipy.errors import KiCadError as KipyError

    documents: List[Dict[str, Any]] = []
    selections: List[Tuple[int, Dict[str, Any]]] = []
    editors = running_editors(timeout_ms=1_000)
    for editor in editors:
        for document in editor.documents:
            documents.append({
                "file": str(document.path), "kind": document.kind, "sheet": document.sheet,
                "unsaved_changes": document.modified, "project_dir": editor.project_dir,
                "project_name": editor.project_name,
            })
            try:
                items = _items(editor.socket, document)
            except (KipyError, KiCadError):
                continue  # closed or busy since; the next look will tell
            if items:
                found = {
                    "file": str(document.path), "kind": document.kind, "sheet": document.sheet,
                    "count": len(items), "items": items[:MAX_ITEMS],
                }
                selections.append((document.kind != "schematic", {**found, "label": label(found)}))
    selections.sort(key=lambda entry: entry[0])
    return {
        "documents": documents,
        "selection": selections[0][1] if selections else None,
        "busy": any(editor.busy for editor in editors),
    }


def _name(item: Dict[str, str]) -> str:
    return item.get("reference") or (f"{item['kind']} {item['name']}" if item.get("name") else "")


def label(selection: Dict[str, Any]) -> str:
    """Return a selection in a few words, such as ``C11`` or ``R1, R2 and 3 wires``."""
    items = selection.get("items") or []
    names = list(dict.fromkeys(filter(None, map(_name, items))))
    others = Counter(item["kind"] for item in items if not _name(item))
    words = names[:4]
    if len(names) > 4:
        words.append(f"{len(names) - 4} more")
    words += [f"{number} {kind}{'s' if number > 1 else ''}" for kind, number in others.items()]
    if extra := int(selection.get("count", 0)) - len(items):
        words.append(f"{extra} more items")
    return " and ".join(filter(None, (", ".join(words[:-1]), words[-1]))) if words else ""


def note(selection: Dict[str, Any]) -> str:
    """Return a selection as a note for the model."""
    lines = [f"Selected in KiCad, in {selection.get('file', '')}"]
    if selection.get("sheet") and selection["sheet"] != "/":
        lines[0] += f", sheet {selection['sheet']}"
    lines[0] += ":"
    for item in selection.get("items") or []:
        words = [item["kind"], _name(item) if item.get("reference") else item.get("name", "")]
        if item.get("value"):
            words.append(f"({item['value']})")
        if not item.get("reference"):
            words.append(f"id {item['id']}")
        lines.append("- " + " ".join(filter(None, words)))
    if extra := int(selection.get("count", 0)) - len(selection.get("items") or []):
        lines.append(f"- and {extra} more")
    return "\n".join(lines)
