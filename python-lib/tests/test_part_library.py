"""Tests for saving a part so that KiCad finds its symbol, footprint and 3D model."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from kiassist_utils.importer import part_library
from kiassist_utils.importer.kicad_lib_importer import add_variant, import_from_symbol_lib
from kiassist_utils.importer.models import FieldSet, ImportedComponent
from kiassist_utils.importer.part_library import (
    Library, PinMismatch, Target, look_up, named_target, panel_folders, project_target, register, save_part,
)
from kiassist_utils.kicad import session
from kiassist_utils.kicad.cli import MIN_API_VERSION, find_kicad_cli, run_kicad_cli
from kiassist_utils.kicad.drafts import drafts
from kiassist_utils.kicad.session import KiCadError
from kiassist_utils.kicad_parser.footprint import Footprint
from kiassist_utils.kicad_parser.library import LibraryDiscovery, find_model, model_is_lost
from kiassist_utils.kicad_parser.symbol_lib import SymbolLibrary
from tests.test_chat_streaming import api  # noqa: F401

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"


def _part(name: str = "X1", pins: str = "12", pads: str = "12", model: Path | None = None, **fields: str) -> ImportedComponent:
    drawn = "".join(
        f'(pin passive line (at {5 * int(n)} 0 90) (length 2.54) (name "P{n}" (effects (font (size 1.27 1.27))))'
        f' (number "{n}" (effects (font (size 1.27 1.27)))))' for n in pins
    )
    copper = "".join(f'(pad "{n}" smd rect (at {2 * int(n)} 0) (size 1 1) (layers "F.Cu" "F.Mask" "F.Paste"))' for n in pads)
    return ImportedComponent(
        name=name, fields=FieldSet(mpn=name, reference="U", **fields),
        symbol_sexpr=f'(symbol "{name}" (property "Reference" "U" (at 0 0 0)) (symbol "{name}_1_1" {drawn}))' if pins else "",
        footprint_sexpr=f'(footprint "{name}" (layer "F.Cu") {copper})' if pads else "",
        model_paths=[model] if model else [],
    )


def _models(footprint: Path) -> list[str]:
    return [str(model[1]) for model in Footprint.load(footprint).models]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = tmp_path / "psu"
    folder.mkdir()
    (folder / "psu.kicad_pro").write_text("{}")
    return folder


@pytest.fixture
def model(tmp_path: Path) -> Path:
    file = tmp_path / "download" / "body.step"
    file.parent.mkdir()
    file.write_text("ISO-10303-21;")
    return file


@pytest.fixture
def settings(tmp_path: Path, monkeypatch) -> Path:
    """The folder of KiCad's settings, with an empty list of symbol libraries and none of footprints."""
    folder = tmp_path / "config" / "11.0"
    folder.mkdir(parents=True)
    (folder / "sym-lib-table").write_text("(sym_lib_table\n  (version 7)\n)\n")
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(folder.parent))
    return folder


class TestIntoTheProject:
    def test_all_three_find_each_other(self, project, model):
        saved = save_part(_part(model=model), project_target(project))
        assert saved.symbol == saved.footprint == "kiassist_parts:X1" and saved.warnings == []

        libraries = LibraryDiscovery(project_dir=project)
        symbol = SymbolLibrary.load(libraries.resolve_symbol_library("kiassist_parts")).find_by_name("X1")
        assert next(p.value for p in symbol.properties if p.key == "Footprint") == "kiassist_parts:X1"
        folder = Path(libraries.resolve_footprint_library("kiassist_parts"))
        [body] = _models(folder / "X1.kicad_mod")
        assert body == "${KIPRJMOD}/RemoteLibrary/kiassist_3d/X1.step"
        assert find_model(body, folder, project).read_text() == "ISO-10303-21;"

    def test_lists_are_written_once_and_keep_what_is_there(self, project):
        (project / "sym-lib-table").write_text('(sym_lib_table\n  (version 7)\n  (lib (name "mine")(type "KiCad")(uri "/m.kicad_sym"))\n)')
        for name in ("X1", "X2"):
            save_part(_part(name), project_target(project))
        text = (project / "sym-lib-table").read_text()
        assert text.count('"mine"') == text.count('"kiassist_parts"') == 1 and "version 7" in text

    def test_uses_the_folders_of_the_panel(self, project, settings):
        assert panel_folders(project).nickname == "kiassist_parts"
        chosen: dict = {"library_prefix": "remote", "providers": [{"provider_id": "p1"}]}
        (settings / "eeschema.json").write_text(json.dumps({"remote_symbols": chosen}))
        assert panel_folders(project).nickname == "remote_parts"  # what KiCad's panel goes on with
        chosen = {"destination_dir": "${KIPRJMOD}/libs", "library_prefix": "KiAssist"}
        (settings / "eeschema.json").write_text(json.dumps({"remote_symbols": chosen}))
        target = project_target(project)
        assert target.symbols == Library("kiassist_parts", project / "libs" / "symbols" / "kiassist_parts.kicad_sym")
        assert target.footprints.path == project / "libs" / "footprints" / "kiassist_parts.pretty"
        assert target.models == project / "libs" / "kiassist_3d"
        # A folder of the user for all projects is no place for the parts of one.
        chosen["destination_dir"] = str(settings)
        (settings / "eeschema.json").write_text(json.dumps({"remote_symbols": chosen}))
        assert panel_folders(project).root == settings and project_target(project).symbols.path.is_relative_to(project)

    @pytest.mark.parametrize("text", ["", "[]", '{"remote_symbols": 5}', '{"remote_symbols": {"destination_dir": "${NO}/x"}}'])
    def test_settings_that_say_nothing(self, project, settings, text):
        (settings / "eeschema.json").write_text(text)
        assert panel_folders(project).root == project / "RemoteLibrary"


class TestExisting:
    def test_second_part_of_a_name(self, project, model):
        """The symbol has to name the footprint that was saved with it, not the one that was there."""
        target = project_target(project)
        save_part(_part(model=model), target)
        saved = save_part(_part(pads="123", model=model), target)
        assert (saved.symbol, saved.footprint) == ("kiassist_parts:X1_2", "kiassist_parts:X1_2")
        assert [Path(p).name for p in saved.model_paths] == ["X1_2.step"]
        library = SymbolLibrary.load(target.symbols.path)
        links = {s.name: next(p.value for p in s.properties if p.key == "Footprint") for s in library.symbols}
        assert links == {"X1": "kiassist_parts:X1", "X1_2": "kiassist_parts:X1_2"}

    def test_replace(self, project, model):
        target = project_target(project)
        save_part(_part(model=model), target)
        model.write_text("new")
        saved = save_part(_part(pads="123", model=model), target, symbol="replace", footprint="replace", model="replace")
        assert saved.symbol == saved.footprint == "kiassist_parts:X1"
        assert [f.name for f in target.footprints.path.iterdir()] == ["X1.kicad_mod"]
        assert (target.models / "X1.step").read_text() == "new"

    def test_the_footprint_that_is_there_is_used(self, project, model):
        target = project_target(project)
        save_part(_part(model=model), target)
        before = (target.footprints.path / "X1.kicad_mod").read_text()
        saved = save_part(_part(model=model), target, symbol="replace", footprint="keep")
        assert saved.footprint == "kiassist_parts:X1" and saved.footprint_path == ""
        assert (target.footprints.path / "X1.kicad_mod").read_text() == before
        with pytest.raises(PinMismatch, match="no pad for pin 3"):  # it is compared with the one that is used
            save_part(_part(pins="123", pads="123"), target, symbol="replace", footprint="keep")

    def test_the_symbol_that_is_there_is_used(self, project):
        target = project_target(project)
        save_part(_part(), target)
        saved = save_part(_part(), target, symbol="keep", footprint="replace")
        assert saved.symbol == "kiassist_parts:X1" and saved.symbol_path == ""
        assert len(SymbolLibrary.load(target.symbols.path).symbols) == 1

    def test_the_model_that_is_there_is_used(self, project, model):
        target = project_target(project)
        save_part(_part(model=model), target)
        save_part(_part(model=model), target, footprint="replace", symbol="replace", model="keep")
        [body] = _models(target.footprints.path / "X1.kicad_mod")
        assert body.endswith("kiassist_3d/X1.step") and len(list(target.models.iterdir())) == 1

    def test_look_up(self, project, model):
        target = project_target(project)
        assert look_up("X/1", target) == part_library.WhatIsThere("X_1")
        save_part(_part("X/1", model=model), target)
        assert look_up("X/1", target) == part_library.WhatIsThere("X_1", True, True, True)


class TestLinks:
    def test_mixed_part_is_not_saved(self, project):
        with pytest.raises(PinMismatch, match="no pad for pin 3") as caught:
            save_part(_part(pins="123"), project_target(project))
        assert caught.value.match.pins_without_pad == ("3",) and not (project / "RemoteLibrary").exists()
        saved = save_part(_part(pins="123"), project_target(project), allow_pin_mismatch=True)
        assert "no pad for pin 3" in saved.warnings[0]

    def test_footprint_without_a_library_is_said(self, project):
        saved = save_part(_part(pads="", footprint="SOIC-8"), project_target(project))
        assert saved.footprint == "" and "SOIC-8 does not say in which library" in saved.warnings[0]

    def test_nothing_to_save(self, project):
        with pytest.raises(KiCadError, match="no symbol and no footprint for X1"):
            save_part(_part(pins="", pads=""), project_target(project))

    def test_one_body_in_several_formats_is_one_model(self, project, model):
        part = _part(model=model)
        model.with_suffix(".wrl").write_text("#VRML")
        part.model_paths = [model.with_suffix(".wrl"), model]
        target = project_target(project)
        assert [Path(p).name for p in save_part(part, target).model_paths] == ["X1.step"]

    def test_model_that_the_download_lacks_is_left_out(self, project):
        part = _part()
        part.footprint_sexpr = part.footprint_sexpr[:-1] + '(model "C:/Users/me/x.step" (offset (xyz 0 0 0))))'
        target = project_target(project)
        save_part(part, target)
        assert _models(target.footprints.path / "X1.kicad_mod") == []


class TestNamedLibraries:
    def test_new_library_gets_into_the_list_for_all_projects(self, tmp_path, settings, project):
        library = named_target(LibraryDiscovery(), project, symbols=str(tmp_path / "mine.kicad_sym")).symbols
        assert library.nickname == "mine"
        assert register(library, "sym", project) == ""
        assert register(library, "sym", project) == ""
        assert [e.nickname for e in LibraryDiscovery().list_symbol_libraries()] == ["mine"]
        assert named_target(LibraryDiscovery(), None, symbols="mine").symbols.path == tmp_path / "mine.kicad_sym"
        # Another file of this name has to have another name in KiCad.
        other = named_target(LibraryDiscovery(), None, symbols=str(tmp_path / "b" / "mine.kicad_sym")).symbols
        assert other.nickname == "mine_2"

    def test_a_list_that_kicad_did_not_make_yet_is_left_to_kicad(self, tmp_path, settings):
        """Else KiCad would take the list with one library for complete, and its own would be missing."""
        said = register(Library("mine", tmp_path / "mine.pretty"), "fp", None)
        assert "Add" in said and "Manage Footprint Libraries" in said
        assert not (settings / "fp-lib-table").exists()

    def test_unknown_library(self):
        with pytest.raises(KiCadError, match="no symbol library Nope"):
            named_target(LibraryDiscovery(), None, symbols="Nope")

    def test_an_open_kicad_reads_the_library_again(self, project, monkeypatch):
        from kipy.errors import LibraryCommandError

        asked, answers = [], [None, LibraryCommandError("not found")]

        class KiCad:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return None

            def reload_library(self, _kind, _scope, names):
                asked.append(names)
                if (answer := answers.pop(0)) is not None:
                    raise answer

        monkeypatch.setattr(session, "editor_sockets", lambda: ["ipc://a"])
        monkeypatch.setattr(session, "running_editors", lambda **_: [
            session.Editor("ipc://a", project_dir=str(project)), session.Editor("ipc://b", project_dir="/another"),
        ])
        monkeypatch.setattr(session, "connect", lambda *_, **__: KiCad())
        library = project_target(project).symbols
        assert register(library, "sym", project) == ""
        assert "still has its old list" in register(library, "sym", project)
        assert asked == [["kiassist_parts"]] * 2


class TestMainWindow:
    """The calls of the importer in the window."""

    COMPONENT = {
        "name": "X1", "import_method": "lcsc", "fields": {"mpn": "X1", "reference": "U", "extra": {"Pitch": "1"}},
        "symbol_sexpr": _part().symbol_sexpr, "footprint_sexpr": _part().footprint_sexpr, "step_data": "SVNPLTEwMzAzLTIxOw==",
    }

    def test_into_the_project(self, api, project):  # noqa: F811
        api._current_project_path = None
        assert "No project is open" in api.importer_commit_to_library(self.COMPONENT, into_project=True)["error"]
        api._current_project_path = str(project / "psu.kicad_pro")
        api._library_index.set_project_dir(project)
        assert api.importer_get_sym_libraries()["libraries"] == []
        saved = api.importer_commit_to_library(self.COMPONENT, into_project=True)
        assert saved["success"] is True and saved["warnings"] == []
        assert saved["symbol_ref"] == saved["footprint_ref"] == "kiassist_parts:X1"
        assert Path(saved["model_paths"][0]).read_text() == "ISO-10303-21;"
        # What was chosen for one project is no default for the next.
        assert api.importer_get_library_defaults()["sym_lib"] == ""

        there = api.importer_check_library_existing("X1", has_symbol=True, has_footprint=True, has_model=True, into_project=True)
        assert (there["symbol_exists"], there["footprint_exists"], there["model_exists"]) == (True, True, True)
        # It can be shown and found without a restart.
        shown = api.importer_get_footprint_sexpr("kiassist_parts", "X1")
        assert shown["step_data"] == self.COMPONENT["step_data"]
        api._library_index.build()
        assert [found["name"] for found in api.importer_search_symbols("X1")["results"]] == ["X1"]

    def test_into_a_library(self, api, tmp_path, settings):  # noqa: F811
        saved = api.importer_commit_to_library(
            self.COMPONENT, sym_lib_path=str(tmp_path / "my.kicad_sym"), fp_lib_path=str(tmp_path / "my.pretty"),
        )
        assert saved["symbol_ref"] == "my:X1" and api.importer_get_library_defaults()["sym_lib"].endswith("my.kicad_sym")
        assert '(model "3dmodels/X1.step"' in Path(saved["footprint_path"]).read_text()
        assert "no symbol library Nope" in api.importer_commit_to_library(self.COMPONENT, sym_lib_nickname="Nope")["error"]


def test_where_kicad_looks_for_a_model(tmp_path, project):
    library = tmp_path / "my.pretty"
    for file in (library / "3dmodels" / "a.step", project / "b.step"):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("")
    assert find_model("3dmodels/a.step", library, project) == library / "3dmodels" / "a.step"
    assert find_model("b.step", library, project) == find_model("${KIPRJMOD}/b.step", library, project) == project / "b.step"
    assert find_model("${FOOTPRINTLIB_DIR}/3dmodels/a.step", library, project) is None
    assert model_is_lost("${FOOTPRINTLIB_DIR}/3dmodels/a.step", library, project)
    assert not model_is_lost("kicad-embed://a.step", library, project)
    # KiCad's own models may only be missing on this computer.
    assert not model_is_lost("${KICAD9_3DMODEL_DIR}/Resistor_SMD.3dshapes/R_0402_1005Metric.step", library, project)


class TestDerivedSymbols:
    LIBRARY = """(kicad_symbol_lib (version 20241209) (generator "test")
      (symbol "Base" (property "Reference" "U" (at 0 0 0)) (property "Value" "Base" (at 0 0 0))
        (property "Datasheet" "base.pdf" (at 0 0 0))
        (symbol "Base_1_1" (pin passive line (at 0 0 0) (length 2.54) (name "A") (number "1"))))
      (symbol "Child" (extends "Base") (property "Value" "Child" (at 0 0 0)) (property "Datasheet" "child.pdf" (at 0 0 0)))
      (symbol "Orphan" (extends "Gone") (property "Value" "Orphan" (at 0 0 0)))
      (symbol "Loop" (extends "Loop")))"""

    @pytest.fixture
    def file(self, tmp_path):
        file = tmp_path / "chips.kicad_sym"
        file.write_text(self.LIBRARY)
        return file

    def test_stands_alone(self, file):
        library = SymbolLibrary.load(file)
        child = library.standalone("Child")
        assert child.extends is None or child.extends == ""
        assert {p.key: p.value for p in child.properties} == {"Reference": "U", "Value": "Child", "Datasheet": "child.pdf"}
        text = str(child.to_tree())
        assert "Child_1_1" in text and "Base" not in text
        assert library.standalone("Nope") is None
        assert library.find_by_name("Base").to_tree() == SymbolLibrary.load(file).find_by_name("Base").to_tree()

    @pytest.mark.parametrize("name", ["Orphan", "Loop"])
    def test_without_what_it_is_made_from(self, file, name):
        with pytest.raises(ValueError):
            SymbolLibrary.load(file).standalone(name)

    def test_import_and_variant(self, file, project):
        (project / "sym-lib-table").write_text(f'(sym_lib_table (lib (name "chips")(type "KiCad")(uri "{file.as_posix()}")))')
        found = import_from_symbol_lib("Child", "chips", project_dir=str(project))
        assert found.success, found.error
        saved = save_part(found.component, project_target(project))
        copy = SymbolLibrary.load(saved.symbol_path)
        assert [s.name for s in copy.symbols] == ["Child"] and "extends" not in Path(saved.symbol_path).read_text()

        made = add_variant("chips", "Child", "Child-B", {"Value": "B"}, project_dir=str(project))
        assert made["success"], made
        assert "extends" not in str(SymbolLibrary.load(file).find_by_name("Child-B").to_tree())


@pytest.mark.kicad
def test_kicad_places_what_was_saved(tmp_path):
    """From KiCad's own library over KiAssist into the project, the schematic, the board and its 3D model."""
    project = tmp_path / "kicad11"
    shutil.copytree(REFERENCE, project)
    schematic = project / "kicad11.kicad_sch"
    share = Path(LibraryDiscovery().resolve_footprint_library("Resistor_SMD")).parents[1]
    body = share / "3dmodels" / "Resistor_SMD.3dshapes" / "R_0402_1005Metric.step"
    if not body.is_file():
        pytest.skip("KiCad's 3D models are not installed")

    part = import_from_symbol_lib("LM358", "Amplifier_Operational").component  # one that is derived from another
    part.name = "LM358 (copy)"
    part.footprint_sexpr = _part(pads="12345678").footprint_sexpr
    part.model_paths = [body]
    saved = save_part(part, project_target(project))
    assert saved.symbol == saved.footprint == "kiassist_parts:LM358__copy_"

    draft = drafts.make(str(schematic), [{"action": "add_symbol", "lib_id": saved.symbol, "name": "amp", "near": "U1"}])
    drafts.place(draft.id)
    text = schematic.read_text()
    assert f'(lib_id "{saved.symbol}")' in text and f'"{saved.footprint}"' in text

    board = project / "kicad11.kicad_pcb"
    draft = drafts.make(str(board), [{"action": "update_from_schematic"}])
    drafts.place(draft.id)
    assert f'(footprint "{saved.footprint}"' in board.read_text()

    def missing_models() -> str:
        code, out, err = run_kicad_cli(find_kicad_cli(MIN_API_VERSION).path, [
            "pcb", "export", "step", "--force", "--output", str(tmp_path / "board.step"), str(board),
        ])
        assert code == 0, out + err
        return "\n".join(line for line in (out + err).splitlines() if "not found" in line.lower())

    assert "LM358" not in missing_models()
    Path(saved.model_paths[0]).unlink()
    assert "LM358" in missing_models()
