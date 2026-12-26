"""What KiCad said about a schematic, kept until something in it changes.

KiCad looks for new requests only every few milliseconds, so each one takes about 13 ms however little it asks for.
An edit reads the same labels, wires and symbols many times.
"""

from __future__ import annotations

from functools import partial
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

#: Questions without arguments that are only asked again after a change.
_READS = frozenset({
    "get_bus_entries", "get_items", "get_junctions", "get_labels", "get_lines", "get_netlist", "get_no_connects",
    "get_sheet_symbols", "get_symbols",
})
#: These hold every item, or follow from them.
_ALL_ITEMS = {"get_items", "get_netlist"}
#: What else may be different after an item was added or changed, by the end of its type.  KiCad joins and cuts wires by itself.
_TOUCHED = {
    "Label": {"get_labels"},
    "NoConnectMarker": {"get_no_connects"},
    "SchematicLine": {"get_lines", "get_junctions"},
    "Junction": {"get_lines", "get_junctions"},
    "SchematicSymbolInstance": {"get_symbols", "get_lines", "get_junctions"},
}


class Remembered:
    """A schematic or one of its sheets, which asks KiCad for the same thing once."""

    def __init__(self, schematic: Any, kept: Optional[Dict[Tuple[bytes, str], List[Any]]] = None) -> None:
        self._schematic = schematic
        self._sheet = schematic.document.SerializeToString()
        # All sheets share one, as a sheet can be there twice.
        self._kept = {} if kept is None else kept

    def for_sheet(self, sheet: Any) -> "Remembered":
        return Remembered(self._schematic.for_sheet(sheet), self._kept)

    def create_items(self, items: Any) -> List[Any]:
        return self._add("create_items", items)

    def update_items(self, items: Any) -> List[Any]:
        return self._add("update_items", items)

    def place_symbol_from_library(self, *args: Any, **kwargs: Any) -> Any:
        return self._add("place_symbol_from_library", *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        found = getattr(self._schematic, name)
        if name in _READS:
            return partial(self._read, name, found)
        if name.startswith("get_") or not callable(found):
            return found
        return partial(self._change, found)

    def _read(self, name: str, ask: Callable[..., Iterable[Any]], *args: Any, **kwargs: Any) -> Any:
        if args or kwargs:
            return ask(*args, **kwargs)
        key = self._sheet, name
        if key not in self._kept:
            self._kept[key] = list(ask())
        return list(self._kept[key])

    def _change(self, make: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        # Also where KiCad refuses, as it may have done a part of it.
        self._kept.clear()
        return make(*args, **kwargs)

    def _add(self, name: str, *args: Any, **kwargs: Any) -> Any:
        kept = dict(self._kept)
        made = self._change(getattr(self._schematic, name), *args, **kwargs)
        touched: Set[str] = set()
        for item in made if isinstance(made, list) else [made]:
            found = next((reads for end, reads in _TOUCHED.items() if type(item).__name__.endswith(end)), None)
            if found is None:
                return made
            touched |= found
        self._kept.update((key, items) for key, items in kept.items() if key[1] not in touched | _ALL_ITEMS)
        # A label or a mark does nothing to the others.
        if name == "create_items" and touched in ({"get_labels"}, {"get_no_connects"}):
            key = (self._sheet, *touched)
            if key in kept:
                self._kept[key] = kept[key] + made
        return made
