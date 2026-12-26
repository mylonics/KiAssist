"""What KiCad said about a schematic is asked again only after a change that may have touched it."""

from __future__ import annotations

from collections import Counter
from types import SimpleNamespace

import pytest

from kiassist_utils.kicad.remembered import Remembered


class LocalLabel:
    pass


class SchematicLine:
    pass


class SchematicSymbolInstance:
    pass


class SheetSymbol:
    pass


class Sheet:
    """Holds items, and counts what it was asked."""

    def __init__(self, name="/", asked=None):
        self.name, self.items, self.asked = name, [], Counter() if asked is None else asked
        self.document = SimpleNamespace(SerializeToString=lambda: name.encode())

    def for_sheet(self, sheet):
        return Sheet(sheet, self.asked)

    def _of(self, read, *kinds):
        self.asked[self.name, read] += 1
        return [item for item in self.items if not kinds or isinstance(item, kinds)]

    def get_labels(self):
        return self._of("labels", LocalLabel)

    def get_lines(self):
        return self._of("lines", SchematicLine)

    def get_symbols(self):
        return self._of("symbols", SchematicSymbolInstance)

    def get_items(self, types=None):
        return self._of("items")

    def get_page_settings(self):
        self.asked[self.name, "page"] += 1

    def create_items(self, items):
        if items is None:
            raise ValueError("refused")
        made = items if isinstance(items, list) else [items]
        self.items += made
        return made

    def remove_items(self, items):
        self.items.clear()


def _asked_again(sheet, change):
    """Return what has to be asked again after *change*."""
    remembered = Remembered(sheet)
    reads = {"labels": remembered.get_labels, "lines": remembered.get_lines, "symbols": remembered.get_symbols, "items": remembered.get_items}
    for read in reads.values():
        read()
    change(remembered)
    before = sheet.asked.copy()
    for read in reads.values():
        read()
    return {name for (_, name), count in (sheet.asked - before).items()}


@pytest.mark.parametrize("item, again", [
    # A new label joins the ones that are known.
    (LocalLabel, {"items"}),
    (SchematicLine, {"items", "lines"}),
    (SchematicSymbolInstance, {"items", "lines", "symbols"}),
    (SheetSymbol, {"items", "labels", "lines", "symbols"}),
])
def test_what_an_added_item_touches(item, again):
    assert _asked_again(Sheet(), lambda sheet: sheet.create_items(item())) == again


def test_anything_may_be_different_after_other_changes():
    everything = {"items", "labels", "lines", "symbols"}
    assert _asked_again(Sheet(), lambda sheet: sheet.remove_items([])) == everything
    assert _asked_again(Sheet(), lambda sheet: sheet.create_items([LocalLabel(), SheetSymbol()])) == everything

    def refused(sheet):
        with pytest.raises(ValueError, match="refused"):
            sheet.create_items(None)

    assert _asked_again(Sheet(), refused) == everything


def test_the_answers_are_those_of_kicad():
    sheet = Remembered(Sheet())
    first = LocalLabel()
    sheet.create_items(first)
    assert sheet.get_labels() == [first]
    second = LocalLabel()
    sheet.create_items([second])
    assert sheet.get_labels() == [first, second]
    # Nobody can change what is remembered.
    sheet.get_labels().clear()
    assert sheet.get_labels() == [first, second]


def test_sheets_share_what_is_forgotten():
    whole = Sheet()
    remembered = Remembered(whole)
    one, other = remembered.for_sheet("/one/"), remembered.for_sheet("/other/")
    for sheet in (one, other, one, other):
        sheet.get_lines()
        sheet.get_labels()
    assert whole.asked == {("/one/", "lines"): 1, ("/other/", "lines"): 1, ("/one/", "labels"): 1, ("/other/", "labels"): 1}
    # The same file can be there as two sheets.
    one.create_items(LocalLabel())
    for sheet in (one, other):
        sheet.get_lines()
        sheet.get_labels()
    assert whole.asked == {("/one/", "lines"): 1, ("/other/", "lines"): 1, ("/one/", "labels"): 1, ("/other/", "labels"): 2}


def test_other_questions_go_to_kicad():
    whole = Sheet()
    remembered = Remembered(whole)
    for _ in range(2):
        remembered.get_page_settings()
        remembered.get_items([1])
    assert whole.asked == {("/", "page"): 2, ("/", "items"): 2}
