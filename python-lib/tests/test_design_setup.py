"""Title blocks and copper layers: what belongs to a design and is no item in it."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from kiassist_utils.kicad import saved_drafts
from kiassist_utils.kicad.changeset import ChangeSet
from kiassist_utils.kicad.design_setup import DesignSetup, apply_all, read_setup
from kiassist_utils.kicad.drafts import DraftStore, drafts
from kiassist_utils.kicad.schematic_edits import EditError
from kiassist_utils.kicad.session import KiCadError, windowless
from kiassist_utils.kicad_parser.pcb import PCBBoard

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"
PLANE = {"action": "add_zone", "net": "GND", "layers": ["In1.Cu"], "points": [[50, 50], [90, 50], [90, 90], [50, 90]]}


def test_a_setup_survives_a_file():
    setup = DesignSetup((("a/b", b"\x00\xff"), ("", b"")), 4)
    assert DesignSetup.from_dict(json.loads(json.dumps(setup.to_dict()))) == setup
    assert setup.other_sheets(DesignSetup((("a/b", b"\x00\xff"), ("", b"x")), 4)) == [""]


@pytest.fixture
def project(tmp_path):
    shutil.copytree(REFERENCE, tmp_path / "kicad11")
    return tmp_path / "kicad11"


def _content(folder: Path):
    return {path.name: path.read_bytes() for path in folder.iterdir()}


def _titles(schematic: Path):
    with windowless(schematic) as kicad:
        document = kicad.get_schematic()
        return {
            sheet.path.path_human_readable or "/": document.for_sheet(sheet).get_title_block() for sheet in document.iter_sheets()
        }


@pytest.mark.kicad
class TestTitleBlock:
    def test_from_draft_to_undo(self, project):
        schematic, was = project / "kicad11.kicad_sch", _content(project)
        draft = drafts.make(str(schematic), [
            {"action": "set_title_block", "title": "Preamp", "revision": "B", "date": "2026-12-26", "comments": ["Prototype"]},
        ], [])
        assert draft.sentences == ["Set the title to Preamp, revision to B, date to 2026-12-26, comment 1 to Prototype"]
        assert not draft.needs_a_look and not draft.changes and _content(project) == was
        # The picture marks the block, which is no item.
        [picture] = draft.to_dict(pictures=True)["pictures"]
        assert picture["marks"] and picture["marks"][0]["kind"] == "changed"

        drafts.place(draft.id)
        [title] = _titles(schematic).values()
        assert (title.title, title.revision, title.date, title.comments[1]) == ("Preamp", "B", "2026-12-26", "Prototype")
        assert saved_drafts.load(draft.id).setup == draft.setup
        DraftStore().undo(draft.id)  # also after a restart
        assert _content(project) == was

    def test_each_sheet_keeps_its_own_title(self, project):
        schematic = project / "kicad11.kicad_sch"
        drafts.place(drafts.make(str(schematic), [{"action": "add_sheet", "name": "Power"}], []).id)

        def after(**what):
            draft = drafts.make(str(schematic), [{"action": "set_title_block", **what}], [])
            drafts.place(draft.id)
            return draft.sentences[0], {name: (title.title, title.revision) for name, title in _titles(schematic).items()}

        said, titles = after(title="Preamp", revision="A")
        assert said.endswith(", the title on the first sheet and the rest on all 2 sheets")
        assert titles == {"/": ("Preamp", "A"), "/Power/": ("", "A")}
        assert after(title="Supply", sheet="Power")[1] == {"/": ("Preamp", "A"), "/Power/": ("Supply", "A")}
        said, titles = after(title="Same", sheet="all")
        assert said == "Set the title to Same on all 2 sheets" and titles == {"/": ("Same", "A"), "/Power/": ("Same", "A")}
        with pytest.raises(EditError, match="There is no sheet 'Logic'. The sheets are /, /Power/"):
            after(title="X", sheet="Logic")

    @pytest.mark.parametrize("what, message", [
        ({}, "Give the title"), ({"comments": {"12": "x"}}, "comments 1 to 9"), ({"comments": 5}, "list of texts"),
    ])
    def test_model_is_told_what_is_wrong(self, project, what, message):
        with pytest.raises(EditError, match=message):
            drafts.make(str(project / "kicad11.kicad_sch"), [{"action": "set_title_block", **what}])

    def test_with_other_changes(self, project):
        schematic, was = project / "kicad11.kicad_sch", _content(project)
        draft = drafts.make(str(schematic), [
            {"action": "edit_symbol", "reference": "R1", "value": "22k"}, {"action": "set_title_block", "revision": "C"},
        ], [])
        smaller = drafts.without(draft.id, [0])
        assert smaller.setup and not smaller.changes
        drafts.place(draft.id)
        text = schematic.read_text(encoding="utf-8")
        assert '"22k"' in text and '(rev "C")' in text
        drafts.undo(draft.id)
        assert _content(project) == was

    def test_an_open_design(self, project):
        """There it changes through KiCad, at once and without a step that Ctrl+Z knows."""
        schematic = project / "kicad11.kicad_sch"
        draft = drafts.make(str(schematic), [
            {"action": "edit_symbol", "reference": "R1", "value": "22k"}, {"action": "set_title_block", "revision": "C"},
        ], [])
        with windowless(schematic) as kicad:
            document = kicad.get_schematic()
            before, value = read_setup(document), next(s for s in document.get_symbols() if s.reference == "R1").value
            apply_all(document, draft.changes, draft.setup, "test")
            assert document.get_title_block().revision == "C"
            assert next(s for s in document.get_symbols() if s.reference == "R1").value == "22k"
            with pytest.raises(KiCadError, match="changed since this draft"):
                apply_all(document, ChangeSet(), draft.setup, "test")
            apply_all(document, draft.changes.inverse(), (draft.setup[1], draft.setup[0]), "test")
            assert read_setup(document) == before
            assert next(s for s in document.get_symbols() if s.reference == "R1").value == value


@pytest.mark.kicad
class TestCopperLayers:
    def test_from_draft_to_undo(self, project):
        board, was = project / "kicad11.kicad_pcb", _content(project)
        draft = drafts.make(str(board), [
            {"action": "set_copper_layers", "count": 4}, PLANE,
            {"action": "set_title_block", "title": "Preamp"},
        ])
        assert draft.sentences[0].startswith("Make it a board with 4 copper layers instead of 2")
        assert draft.sentences[1].startswith("Add a copper zone for GND on In1.Cu")
        drafts.place(draft.id)
        found = PCBBoard.load(board)
        assert found.layers == ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"] and found.zones[-1].layers == ["In1.Cu"]
        assert '(title "Preamp")' in board.read_text(encoding="utf-8")
        with pytest.raises(EditError, match="In1.Cu, In2.Cu would go, and 1 item is on there"):
            drafts.make(str(board), [{"action": "set_copper_layers", "count": 2}])
        drafts.undo(draft.id)
        assert _content(project) == was

    @pytest.mark.parametrize("count", [3, 0, 34, "4", True])
    def test_numbers_that_no_board_has(self, project, count):
        with pytest.raises(EditError, match="an even number from 2 to 32"):
            drafts.make(str(project / "kicad11.kicad_pcb"), [{"action": "set_copper_layers", "count": count}])

    def test_an_open_board(self, project):
        """A layer comes before what goes onto it, and goes after it."""
        board = project / "kicad11.kicad_pcb"
        draft = drafts.make(str(board), [
            {"action": "set_copper_layers", "count": 4}, PLANE,
        ])
        with windowless(board) as kicad:
            document = kicad.get_board()
            before, zones = read_setup(document), len(document.get_zones())
            apply_all(document, draft.changes, draft.setup, "test")
            assert document.get_copper_layer_count() == 4 and len(document.get_zones()) == zones + 1
            apply_all(document, draft.changes.inverse(), (draft.setup[1], draft.setup[0]), "test")
            assert read_setup(document) == before and len(document.get_zones()) == zones
