"""What an edit changes in a design, as finished KiCad items.

An edit is worked out on a copy of the design.  Comparing the copy before and
after gives a :class:`ChangeSet`, which goes into the real design as one
commit, so it is one undo step in KiCad.  Its inverse takes the edit back.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, Dict, Iterable, List, Tuple

from .session import KiCadError

#: Identifies a sheet: the ids of the sheets that lead to it.  ``""`` on boards.
SheetKey = str


@dataclass(frozen=True)
class Item:
    """One drawn item, for example a symbol, a wire or a track."""

    sheet: SheetKey
    wrapper: Any  #: the ``kipy`` object, never changed after it was read

    @property
    def id(self) -> str:
        return self.wrapper.id.value

    @property
    def kind(self) -> str:
        return type(self.wrapper).__name__

    @cached_property
    def content(self) -> bytes:
        """What the item says, for comparing two readings in one session.

        Loading a design again gives some items new ids and rounds others, so
        readings of two sessions must not be compared.
        """
        proto = type(self.wrapper.proto)()
        proto.CopyFrom(self.wrapper.proto)
        alternates = ""
        if self.kind == "SchematicSymbolInstance":
            # KiCad renames and renumbers its stored drawing of a symbol when
            # the symbol is created again.  Only the chosen pin functions in
            # it belong to this symbol.
            alternates = repr(sorted(
                (pin.number, pin.active_alternate)
                for pin in self.wrapper.definition.pins if pin.active_alternate
            ))
            proto.ClearField("definition")
            proto.ClearField("lib_id")
        elif self.kind == "Zone":
            # KiCad fills zones itself.
            proto.ClearField("filled")
            proto.ClearField("filled_polygons")
        return proto.SerializeToString(deterministic=True) + alternates.encode()


Snapshot = Dict[Tuple[SheetKey, str], Item]


def sheet_key(sheet: Any) -> SheetKey:
    """Return the key of a ``kipy`` sheet instance or sheet path."""
    path = getattr(sheet, "path", sheet)
    path = getattr(path, "path", path)
    return "/".join(part.value for part in path)


def _sheet_view(document: Any, key: SheetKey) -> Any:
    """Return *document* bound to one sheet; boards have only themselves."""
    if not key:
        return document
    from kipy.common_types import SheetPath
    from kipy.proto.common.types import KIID

    path = SheetPath()
    path.path = [KIID(value=part) for part in key.split("/")]
    return document.for_sheet(path)


def is_schematic(document: Any) -> bool:
    return hasattr(document, "get_hierarchy")


def take_snapshot(document: Any) -> Snapshot:
    """Read every item of a schematic or board."""
    items: Snapshot = {}
    if is_schematic(document):
        for sheet in document.iter_sheets():
            key = sheet_key(sheet)
            for wrapper in document.for_sheet(sheet).get_items():
                items[key, wrapper.id.value] = Item(key, wrapper)
    else:
        for wrapper in document.get_items():
            if not _belongs_to_another(wrapper):
                items["", wrapper.id.value] = Item("", wrapper)
    return items


def _belongs_to_another(wrapper: Any) -> bool:
    """True for board items KiCad makes again when what they belong to changes."""
    from kipy.proto.board.board_types_pb2 import ZoneType

    kind = type(wrapper).__name__
    return kind in ("Pad", "Field") or kind == "Zone" and wrapper.type == ZoneType.ZT_TEARDROP


@dataclass(frozen=True)
class ChangeSet:
    """The difference between two snapshots of one design."""

    created: Tuple[Item, ...] = ()
    removed: Tuple[Item, ...] = ()
    #: ``(before, after)``
    updated: Tuple[Tuple[Item, Item], ...] = field(default=())

    def __bool__(self) -> bool:
        return bool(self.created or self.removed or self.updated)

    @property
    def sheets(self) -> List[SheetKey]:
        """Every sheet that is touched, in a stable order."""
        items = [*self.created, *self.removed, *(after for _, after in self.updated)]
        return sorted({item.sheet for item in items})

    def in_steps(self) -> List["ChangeSet"]:
        """Return the parts of the change that KiCad can take as one commit each.

        KiCad does not know a new sheet before the commit with it is finished,
        so what is on it comes afterwards.  Nearly always there is one step.
        """
        new = [f"{item.sheet}/{item.id}/" for item in self.created if item.kind == "SheetSymbol"]
        if not new:
            return [self]
        steps: Dict[int, List[Item]] = {}
        for item in self.created:
            steps.setdefault(sum(f"{item.sheet}/".startswith(sheet) for sheet in new), []).append(item)
        first = ChangeSet(tuple(steps.pop(0, ())), self.removed, self.updated)
        return [first, *(ChangeSet(tuple(steps[level])) for level in sorted(steps))]

    def inverse(self) -> "ChangeSet":
        """Return the change that takes this one back."""
        return ChangeSet(self.removed, self.created, tuple((after, before) for before, after in self.updated))


def _once(items: Iterable[Item]) -> Tuple[Item, ...]:
    """Drop repeats: a sheet file used twice shows the same item on both sheets."""
    found: Dict[str, Item] = {}
    for item in items:
        found.setdefault(item.id, item)
    return tuple(found.values())


def compare(before: Snapshot, after: Snapshot) -> ChangeSet:
    """Return what turned *before* into *after*."""
    return ChangeSet(
        created=_once(item for key, item in after.items() if key not in before),
        removed=_once(item for key, item in before.items() if key not in after),
        updated=tuple(
            (before[key], item)
            for key, item in after.items()
            if key in before and before[key].content != item.content
        ),
    )


def _sendable(item: Item, *, new: bool) -> Any:
    """Return the item as KiCad wants to receive it."""
    if item.kind != "SchematicSymbolInstance":
        return item.wrapper
    wrapper = type(item.wrapper)(item.wrapper.proto)  # a copy
    if not new:
        # Sending the symbol's drawing again makes KiCad 11.0 store a second
        # copy of it in the file.  Without it, KiCad keeps the one it has.
        wrapper.proto.ClearField("definition")
    return wrapper


def apply_changes(document: Any, changes: ChangeSet, message: str) -> int:
    """Make *changes* in *document*, or nothing at all.

    Returns in how many commits: as many times the user has to undo in KiCad.
    """
    if not changes:
        return 0
    done: List[ChangeSet] = []
    steps = changes.in_steps()
    for step in steps:
        try:
            _commit(document, step, message)
        except KiCadError:
            for earlier in reversed(done):
                _commit(document, earlier.inverse(), f"{message} (taken back)")
            raise
        done.append(step)
    return len(steps)


def _commit(document: Any, changes: ChangeSet, message: str) -> None:
    from kipy.errors import KiCadError as KipyError

    # What is on a sheet goes along with it.
    gone = tuple(
        f"{item.sheet}/{item.id}" for item in changes.removed if item.kind == "SheetSymbol"
    )
    commit = document.begin_commit()
    try:
        for key in changes.sheets:
            if any(f"{key}/".startswith(f"{sheet}/") for sheet in gone):
                continue
            view = _sheet_view(document, key)
            removed = [item.wrapper for item in changes.removed if item.sheet == key]
            updated = [_sendable(after, new=False) for _, after in changes.updated if after.sheet == key]
            created = [_sendable(item, new=True) for item in changes.created if item.sheet == key]
            if removed:
                view.remove_items(removed)
            if updated:
                view.update_items(updated)
            if created:
                view.create_items(created)
        document.push_commit(commit, message)
    except KipyError as exc:
        try:
            document.drop_commit(commit)
        except KipyError:
            pass  # the first error says more
        raise KiCadError(f"KiCad did not accept the change, so nothing was changed: {exc}") from exc


def read_items(document: Any, changes: ChangeSet) -> List[Item]:
    """Return the items that *changes* added or changed, as they are now."""
    current = take_snapshot(document)
    wanted = [*changes.created, *(after for _, after in changes.updated)]
    return [found for item in wanted if (found := current.get((item.sheet, item.id))) is not None]


def still_the_same(document: Any, items: Iterable[Item]) -> bool:
    """True when *items*, read earlier from *document*, have not changed."""
    current = take_snapshot(document)
    return all(
        (found := current.get((item.sheet, item.id))) is not None and found.content == item.content
        for item in items
    )
