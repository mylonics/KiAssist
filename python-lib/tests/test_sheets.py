"""Tests for hierarchical sheets that the assistant adds."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from kiassist_utils.kicad.changeset import ChangeSet, Item, apply_changes, read_items, still_the_same, take_snapshot
from kiassist_utils.kicad.circuit import read_circuit
from kiassist_utils.kicad.drafts import DraftStore, drafts
from kiassist_utils.kicad.schematic_edits import EditError
from kiassist_utils.kicad.session import KiCadError, windowless

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"

SUPPLY = [
    {"action": "add_sheet", "name": "Power supply"},
    {"action": "add_block", "sheet": "/Power supply/",
     "parts": [{"name": "l", "lib_id": "Device:L", "value": "4.7uH"}, {"name": "c", "lib_id": "Device:C", "value": "10uF"}],
     "connections": [{"net": "IN", "pins": ["l.1"]}, {"net": "+3V3", "pins": ["l.2", "c.1"]}, {"net": "GND", "pins": ["c.2"]}]},
    {"action": "add_symbol", "lib_id": "Device:R", "name": "r", "x": 60, "y": 120, "value": "10k", "sheet": "Power supply"},
    {"action": "add_label", "pin": "r.1", "text": "IN", "kind": "hierarchical", "shape": "input"},
    {"action": "add_label", "pin": "r.2", "text": "SENSE", "kind": "hierarchical", "shape": "output"},
    {"action": "add_sheet_pins", "sheet": "Power supply"},
    {"action": "connect", "pins": ["Power supply.IN"], "net": "+5V"},
    {"action": "connect", "pins": ["/Power supply/.SENSE"], "net": "V_SENSE"},
]


@pytest.fixture
def root(tmp_path):
    shutil.copytree(REFERENCE, tmp_path / "kicad11")
    return tmp_path / "kicad11" / "kicad11.kicad_sch"


@pytest.mark.kicad
def test_from_draft_to_undo(root):
    was = {path.name: path.read_bytes() for path in root.parent.iterdir()}
    draft = drafts.make(str(root), SUPPLY, ["+5V", "+3V3", "GND", "V_SENSE", "IN"])
    assert draft.sentences[0].startswith("Add the sheet /Power supply/ with the file power_supply.kicad_sch at ")
    assert draft.sentences[5] == "Add pins IN, SENSE to the sheet /Power supply/"
    # Nothing drives the new supply, and that is all.
    assert {issue.message for issue in draft.new_issues if issue.severity == "error"} == {
        "Input Power pin not driven by any Output Power pins"
    }
    assert [picture.title for picture in draft.pictures] == ["/Power supply/", "/"]
    assert [picture.title for picture in drafts.before_pictures(draft.id)] == ["/"]
    assert {path.name: path.read_bytes() for path in root.parent.iterdir()} == was

    drafts.place(draft.id)
    circuit = read_circuit(str(root))
    coil = circuit.parts["L1"]
    assert coil.sheet == "/Power supply/" and coil.pin("1").net == "+5V"
    assert (root.parent / "power_supply.kicad_sch").is_file()

    # Also after a restart, when only the file of the draft is left.
    DraftStore().undo(draft.id)
    assert {path.name: path.read_bytes() for path in root.parent.iterdir()} == was


@pytest.mark.kicad
def test_into_an_open_schematic_and_back(root):
    draft = drafts.make(str(root), SUPPLY)
    with windowless(root, libraries="symbol") as kicad:
        there = kicad.get_schematic()
        before = {key: item.content for key, item in take_snapshot(there).items()}
        assert apply_changes(there, draft.changes, "place") == 2  # the sheet, then what is on it
        placed = read_items(there, draft.changes)
        assert len(placed) == len(draft.changes.created) + len(draft.changes.updated)
        assert [sheet.path.path_human_readable for sheet in there.iter_sheets()] == ["/", "/Power supply/"]
        assert {item.kind for item in placed} >= {"SheetSymbol", "HierarchicalLabel", "SchematicSymbolInstance"}
        assert still_the_same(there, placed)
        apply_changes(there, draft.changes.inverse(), "undo")
        assert {key: item.content for key, item in take_snapshot(there).items()} == before

        # When the second step does not work, the first one does not stay.
        broken = next(item for item in draft.changes.created if "/" in item.sheet)
        wrong = ChangeSet((*draft.changes.created, Item(f"{broken.sheet}/00000000-0000-0000-0000-000000000000", broken.wrapper)))
        with pytest.raises(KiCadError, match="nothing was changed"):
            apply_changes(there, wrong, "place")
        assert {key: item.content for key, item in take_snapshot(there).items()} == before


@pytest.mark.kicad
def test_a_sheet_in_a_sheet_that_grows(root):
    drafts.place(drafts.make(str(root), [{"action": "add_sheet", "name": "Top", "file": "Top.kicad_sch", "x": 30, "y": 30}]).id)
    names = [f"D{number}" for number in range(12)]
    draft = drafts.make(str(root), [
        {"action": "add_sheet", "name": "Low", "sheet": "/Top/", "width": 20, "height": 10},
        *({"action": "add_label", "text": name, "kind": "hierarchical", "shape": "bidirectional", "sheet": "/Top/Low/", "x": 50, "y": 50 + 5 * at}
          for at, name in enumerate(names)),
        {"action": "add_sheet_pins", "sheet": "/Top/Low/", "names": names[:2], "side": "right"},
        {"action": "add_sheet_pins", "sheet": "/Top/Low/"},
    ])
    assert draft.sentences[-2] == "Add pins D0, D1 to the sheet /Top/Low/"
    box = next(item.wrapper for item in draft.changes.created if item.kind == "SheetSymbol")
    assert [(pin.text.value, pin.side) for pin in box.pins][:3] == [("D0", 2), ("D1", 2), ("D10", 1)]
    assert box.size.y == 11 * 2_540_000 and max(pin.position.y for pin in box.pins) < box.position.y + box.size.y
    drafts.place(draft.id)
    assert (root.parent / "low.kicad_sch").is_file()


@pytest.mark.kicad
def test_a_file_that_is_there_is_not_touched(root):
    (root.parent / "power.kicad_sch").write_text("mine")
    with pytest.raises(EditError, match="already a file power.kicad_sch"):
        drafts.make(str(root), [{"action": "add_sheet", "name": "Power"}])
    draft = drafts.make(str(root), [{"action": "add_sheet", "name": "Power", "file": "supply.kicad_sch"}])
    (root.parent / "supply.kicad_sch").write_text("made since")
    with pytest.raises(KiCadError, match="does not overwrite"):
        drafts.place(draft.id)
    assert (root.parent / "supply.kicad_sch").read_text() == "made since"


@pytest.mark.kicad
@pytest.mark.parametrize("changes, message", [
    ([{"action": "add_sheet", "name": "a/b"}], "without /"),
    ([{"action": "add_sheet", "name": "A", "file": "../a.kicad_sch"}], "plain name"),
    ([{"action": "add_sheet", "name": "A", "file": "KICAD11.kicad_sch"}], "sheet of this design already"),
    ([{"action": "add_sheet", "name": "A"}, {"action": "add_sheet", "name": "A", "file": "b.kicad_sch"}], "already a sheet /A/"),
    ([{"action": "add_sheet", "name": "A"}, {"action": "add_sheet_pins", "sheet": "A"}], "has its pin already"),
    ([{"action": "add_sheet", "name": "A"}, {"action": "add_sheet_pins", "sheet": "A", "names": ["X"]}], "no hierarchical label 'X'"),
    ([{"action": "add_sheet", "name": "A"}, {"action": "connect", "pins": ["A.X"], "net": "X"}], "has no pins yet"),
    ([{"action": "add_sheet_pins", "sheet": "/"}], "first sheet"),
    ([*SUPPLY[:6], {"action": "connect", "pins": ["Power supply.IN", "R1.1"]}], "Give a net to connect it"),
])
def test_what_can_not_be_done(root, changes, message):
    with pytest.raises(EditError, match=message):
        drafts.make(str(root), changes)
