"""What belongs to a design as a whole and is no item in it: its title blocks and the number of copper layers.

KiCad changes them at once, outside of a commit, so Ctrl+Z does not bring them
back.  They are handled like the rules of a board: a :class:`DesignSetup` holds
all of them at one moment, and placing a draft, or taking it back, puts one in
place of another.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .changeset import ChangeSet, SheetKey, apply_changes, is_schematic, sheet_key
from .geometry import MM, Box, page_frame
from .session import KiCadError
from .symbol_items import EditError

__all__ = [
    "SETUP_EDITS", "TITLE_EDIT", "TITLE_OF_SHEET", "DesignSetup", "apply_all", "read_setup", "set_copper_layers", "set_titles", "title_areas",
]

#: ``action: (required, optional)`` keys.  Of the sheets of a schematic each can have its own.
TITLE_EDIT: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "set_title_block": ((), ("title", "revision", "date", "company", "comments")),
}
TITLE_OF_SHEET = {action: (required, (*optional, "sheet")) for action, (required, optional) in TITLE_EDIT.items()}
#: The actions that change it.
SETUP_EDITS = frozenset({*TITLE_EDIT, "set_copper_layers"})

#: The title block of KiCad's own drawing sheet, in its lower right corner.
_TITLE_SIZE = 108 * MM, 34 * MM
_COMMENTS = 9
_MOST_LAYERS = 32


@dataclass(frozen=True)
class DesignSetup:
    """The title block of each sheet, in KiCad's own form, and the copper layers of a board (0 for a schematic)."""

    titles: Tuple[Tuple[SheetKey, bytes], ...] = ()
    copper_layers: int = 0

    def other_sheets(self, other: "DesignSetup") -> List[SheetKey]:
        """Return the sheets with another title block in *other*."""
        theirs = dict(other.titles)
        return [key for key, title in self.titles if theirs.get(key) != title]

    def to_dict(self) -> Dict[str, Any]:
        """For keeping it in a file."""
        return {"titles": [[key, title.hex()] for key, title in self.titles], "copper_layers": self.copper_layers}

    @classmethod
    def from_dict(cls, saved: Mapping[str, Any]) -> "DesignSetup":
        return cls(tuple((key, bytes.fromhex(title)) for key, title in saved["titles"]), saved["copper_layers"])


# ------------------------------------------------------- reading and writing


def _views(document: Any) -> List[Tuple[SheetKey, Any]]:
    """Return each sheet with a file of its own, or the board."""
    if not is_schematic(document):
        return [("", document)]
    found: Dict[str, Tuple[SheetKey, Any]] = {}
    for sheet in document.iter_sheets():
        # A sheet that is used twice has one title block.
        found.setdefault(sheet.filename, (sheet_key(sheet), document.for_sheet(sheet)))
    return list(found.values())


def _title(view: Any) -> Any:
    return view.get_title_block() if hasattr(view, "get_title_block") else view.get_title_block_info()


def _write_title(view: Any, title: Any) -> None:
    (view.set_title_block if hasattr(view, "set_title_block") else view.set_title_block_info)(title)


def read_setup(document: Any) -> DesignSetup:
    """Read the setup of a ``kipy`` schematic or board."""
    titles = tuple((key, _title(view).proto.SerializeToString(deterministic=True)) for key, view in _views(document))
    return DesignSetup(titles, 0 if is_schematic(document) else document.get_copper_layer_count())


def _apply(document: Any, now: DesignSetup, wanted: DesignSetup) -> None:
    from kipy.common_types import TitleBlockInfo
    from kipy.errors import KiCadError as KipyError

    if read_setup(document) != now:
        raise KiCadError("The title block or the layers were changed since this draft. Make the draft again.")
    try:
        if now.copper_layers != wanted.copper_layers:
            _set_layers(document, wanted.copper_layers)
        titles, changed = dict(wanted.titles), wanted.other_sheets(now)
        for key, view in _views(document):
            if key in changed:
                title = TitleBlockInfo()
                title.proto.ParseFromString(titles[key])
                _write_title(view, title)
    except KipyError as exc:
        raise KiCadError(f"KiCad did not accept the change: {exc}") from exc


def apply_all(
    document: Any, changes: ChangeSet, setup: Optional[Tuple[DesignSetup, DesignSetup]], message: str,
) -> int:
    """Make *changes* and put the second setup in place of the first, or do nothing at all.

    A layer has to be there before anything goes onto it, and goes when nothing
    is left on it.  Returns the number of commits, see :func:`.changeset.apply_changes`.
    """
    if setup is None:
        return apply_changes(document, changes, message)
    now, wanted = setup
    if wanted.copper_layers > now.copper_layers:
        _apply(document, now, wanted)
        try:
            return apply_changes(document, changes, message)
        except KiCadError:
            _apply(document, wanted, now)
            raise
    steps = apply_changes(document, changes, message)
    try:
        _apply(document, now, wanted)
    except KiCadError:
        apply_changes(document, changes.inverse(), f"{message} (taken back)")
        raise
    return steps


# -------------------------------------------------------------------- edits


def set_titles(
    document: Any, sheet: Optional[str] = None, title: Optional[str] = None, revision: Optional[str] = None,
    date: Optional[str] = None, company: Optional[str] = None, comments: Any = None,
) -> str:
    """Change the title blocks and return a sentence.

    Without *sheet* the revision, the date and the company go onto every sheet
    and the rest onto the first one, because each sheet has a title of its own.
    """
    own = {"title": title, "comments": _comments(comments)}
    shared = {"revision": revision, "date": date, "company": company}
    said = [f"{name} to {str(text) or 'empty'}" for name, text in (("title", title), *shared.items()) if text is not None]
    said += [f"comment {number} to {text or 'empty'}" for number, text in (own["comments"] or {}).items()]
    if not said:
        raise EditError("Give the title, revision, date, company or comments.")
    views = _views(document)
    names = _sheet_names(document) if is_schematic(document) else {}
    everywhere = sheet is not None and sheet.strip("/ ").lower() == "all" and "all" not in {name.strip("/").lower() for name in names}
    if sheet is not None and not everywhere and names:
        key = next((key for name, key in names.items() if name.strip("/").lower() == sheet.strip("/ ").lower()), None)
        if key is None:
            raise EditError(f"There is no sheet {sheet!r}. The sheets are {', '.join(names)}.")
        views = [(at, view) for at, view in views if at == key]
        if not views:
            raise EditError(f"The sheet {sheet} is used more than once and has the title block of the other one.")
    for number, (_key, view) in enumerate(views):
        block = _title(view)
        for name, text in {**shared, **(own if not number or everywhere else {})}.items():
            if text is not None:
                setattr(block, name, text if name == "comments" else str(text))
        _write_title(view, block)
    where, every = "", f"all {len(views)} sheets"
    if len(views) > 1:
        only_own = all(text is None for text in shared.values())
        where = f" on {every}" if everywhere or all(text is None for text in own.values()) else " on the first sheet" if only_own else (
            f", the title{' and the comments' if own['comments'] else ''} on the first sheet and the rest on {every}"
        )
    return f"Set the {', '.join(said)}{where}"


def _comments(given: Any) -> Optional[Dict[int, str]]:
    """Return the comments by their number, from a list or an object."""
    if given is None:
        return None
    if isinstance(given, str):
        given = [given]
    try:
        pairs: Iterable[Tuple[Any, Any]] = given.items() if isinstance(given, Mapping) else enumerate(given, start=1)
        found = {int(number): str(text) for number, text in pairs}
    except (TypeError, ValueError):
        raise EditError('comments is a list of texts, or an object such as {"1": "Prototype"}.') from None
    if any(not 1 <= number <= _COMMENTS for number in found):
        raise EditError(f"A title block has the comments 1 to {_COMMENTS}.")
    return found


def _sheet_names(schematic: Any) -> Dict[str, SheetKey]:
    return {sheet.path.path_human_readable or "/": sheet_key(sheet) for sheet in schematic.iter_sheets()}


def title_areas(document: Any, sheets: Sequence[SheetKey]) -> Dict[SheetKey, Box]:
    """Return where the title block of each of *sheets* is drawn, to show it."""
    if not is_schematic(document):
        return {}
    width, height = _TITLE_SIZE
    frames = {key: page_frame(view) for key, view in _views(document) if key in sheets}
    return {
        key: Box(frame.right - width, frame.bottom - height, frame.right, frame.bottom) for key, frame in frames.items() if frame
    }


def _set_layers(board: Any, count: int) -> None:
    from kipy.util.board_layer import is_copper_layer

    board.set_enabled_layers(count, [layer for layer in board.get_enabled_layers() if not is_copper_layer(layer)])


def _on_layers(board: Any, layers: Sequence[int]) -> int:
    """Return how many tracks, zones and drawings are on *layers*."""
    count = 0
    for item in board.get_items():
        on = getattr(item, "layers", None) if type(item).__name__ == "Zone" else [getattr(item, "layer", None)]
        count += type(item).__name__ != "Pad" and any(layer in layers for layer in on or ())
    return count


def set_copper_layers(board: Any, count: int) -> str:
    """Give the board *count* copper layers and return a sentence."""
    from kipy.util.board_layer import canonical_name, is_copper_layer

    if isinstance(count, bool) or not isinstance(count, int) or not 2 <= count <= _MOST_LAYERS or count % 2:
        raise EditError(f"count must be an even number from 2 to {_MOST_LAYERS}.")
    before = board.get_copper_layer_count()
    if count == before:
        raise EditError(f"The board has {count} copper layers already.")
    if count < before:
        # In1.Cu to In30.Cu, in this order.
        inner = sorted(
            (layer for layer in board.get_enabled_layers() if is_copper_layer(layer) and canonical_name(layer).startswith("In")),
            key=lambda layer: int(canonical_name(layer)[2:-3]),
        )
        going = inner[count - 2:]
        if there := _on_layers(board, going):
            raise EditError(
                f"{', '.join(canonical_name(layer) for layer in going)} would go, and {there} item{'s are' if there > 1 else ' is'} "
                "on there. Remove them first, or move them to another layer."
            )
    _set_layers(board, count)
    said = f"Make it a board with {count} copper layers instead of {before}"
    return said + (", at equal distances until the stackup of the board maker is entered in Board Setup" if count > 2 else "")
