"""Tests for the files of a design: finding, copying and replacing them."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiassist_utils.kicad import design as designs
from kiassist_utils.kicad import session
from kiassist_utils.kicad.design import find_design, format_version, read_saved, replace_files, write_copy
from kiassist_utils.kicad.session import Editor, KiCadError, OpenDocument


def _sheet(*files: str) -> str:
    return "(kicad_sch (version 20261130)" + "".join(
        f'(sheet (at 0 0) (property "Sheetfile" "{name}" (at 0 0 0)))' for name in files
    ) + ")"


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A project with a sheet in a folder, which has a sheet of its own."""
    (tmp_path / "sub").mkdir()
    (tmp_path / "psu.kicad_pro").write_text("{}")
    (tmp_path / "psu.kicad_pcb").write_text("(kicad_pcb (version 20261031))")
    (tmp_path / "psu.kicad_sch").write_text(_sheet("sub/buck.kicad_sch"))
    (tmp_path / "sub" / "buck.kicad_sch").write_text(_sheet("filter.kicad_sch"))
    (tmp_path / "sub" / "filter.kicad_sch").write_text(_sheet())
    return tmp_path


class TestFindDesign:
    @pytest.mark.parametrize("name", ["psu.kicad_pro", "psu.kicad_sch"])
    def test_schematic(self, project, name):
        found = find_design(project / name)
        assert (found.root.name, found.is_board, found.sheet_file) == ("psu.kicad_sch", False, "")

    def test_board(self, project):
        found = find_design(project / "psu.kicad_pcb")
        assert found.is_board and found.partner().root.name == "psu.kicad_sch"

    def test_sheet_leads_to_the_whole_schematic(self, project):
        found = find_design(project / "sub" / "filter.kicad_sch")
        assert (found.root, found.sheet_file) == (project / "psu.kicad_sch", "sub/filter.kicad_sch")

    def test_sheet_that_nothing_uses(self, project):
        other = project / "sub" / "old.kicad_sch"
        other.write_text(_sheet())
        assert find_design(other).root == other

    def test_several_top_level_sheets(self, project):
        (project / "psu.kicad_pro").write_text(json.dumps(
            {"schematic": {"top_level_sheets": [{"filename": "a.kicad_sch"}, {"filename": "b.kicad_sch"}]}}
        ))
        with pytest.raises(KiCadError, match="2 top-level sheets"):
            find_design(project / "psu.kicad_pro")

    @pytest.mark.parametrize("name", ["none.kicad_sch", "notes.txt"])
    def test_not_a_design(self, project, name):
        with pytest.raises(KiCadError):
            find_design(project / name)


class TestFiles:
    def test_all_sheets_are_read(self, project):
        files = read_saved(find_design(project / "psu.kicad_pro"))
        assert sorted(files) == ["psu.kicad_sch", "sub/buck.kicad_sch", "sub/filter.kicad_sch"]

    @pytest.mark.parametrize("name", ["../secret.kicad_sch", "/etc/x.kicad_sch", "${HOME}/x.kicad_sch"])
    def test_sheets_outside_the_project_are_refused(self, project, name):
        (project / "psu.kicad_sch").write_text(_sheet(name))
        with pytest.raises(KiCadError, match="outside the project"):
            read_saved(find_design(project / "psu.kicad_pro"))

    def test_copy_still_finds_the_libraries_of_the_project(self, project, tmp_path_factory):
        (project / "sym-lib-table").write_text('(lib (name "own") (uri "${KIPRJMOD}/own.kicad_sym"))')
        design, target = find_design(project / "psu.kicad_pro"), tmp_path_factory.mktemp("copy")
        root = write_copy(design, read_saved(design), target)
        assert root == target / "psu.kicad_sch"
        assert (target / "sub" / "filter.kicad_sch").is_file() and (target / "psu.kicad_pro").is_file()
        assert f'"{project.as_posix()}/own.kicad_sym"' in (target / "sym-lib-table").read_text()

    def test_format_version(self):
        assert format_version(b"(kicad_sch\n\t(version 20261130)\n") == 20261130
        assert format_version(b"") == 0


class TestReplaceFiles:
    def test_all_are_written(self, tmp_path):
        (tmp_path / "a").write_bytes(b"1")
        replace_files(tmp_path, {"a": b"2", "b": b"3"}, {"a": b"1", "b": None})
        assert (tmp_path / "a").read_bytes() == b"2" and (tmp_path / "b").read_bytes() == b"3"
        assert len(list(tmp_path.iterdir())) == 2

    def test_nothing_is_written_when_a_file_changed(self, tmp_path):
        (tmp_path / "a").write_bytes(b"1")
        (tmp_path / "b").write_bytes(b"changed by the user")
        with pytest.raises(KiCadError, match="changed in the meantime"):
            replace_files(tmp_path, {"a": b"2", "b": b"3"}, {"a": b"1", "b": b"1"})
        assert (tmp_path / "a").read_bytes() == b"1"

    def test_a_failure_part_way_is_taken_back(self, tmp_path, monkeypatch):
        for name in "ab":
            (tmp_path / name).write_bytes(b"1")
        real, calls = designs.os.replace, []

        def fails_the_second_time(source, target):
            calls.append(target)
            if len(calls) == 2:
                raise OSError("disk full")
            real(source, target)

        monkeypatch.setattr(designs.os, "replace", fails_the_second_time)
        with pytest.raises(KiCadError, match="nothing was changed"):
            replace_files(tmp_path, {"a": b"2", "b": b"2"}, {"a": b"1", "b": b"1"})
        assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == {"a": b"1", "b": b"1"}


class TestOpenInKiCad:
    """What happens around a design that KiCad has open."""

    def _editor(self, monkeypatch, *documents: OpenDocument, busy: bool = False) -> None:
        editor = Editor("ipc://x", "11.0.0", busy=busy, documents=documents)
        monkeypatch.setattr(session, "running_editors", lambda *_a, **_k: [editor])
        monkeypatch.setattr(session, "editor_sockets", lambda: ["ipc://x"])

    def test_editor_is_found(self, project, monkeypatch):
        self._editor(monkeypatch, OpenDocument("schematic", project / "psu.kicad_sch", False))
        assert designs.editor_of(find_design(project / "psu.kicad_pro")).socket == "ipc://x"
        assert designs.editor_of(find_design(project / "psu.kicad_pcb")) is None

    def test_open_without_an_answer_is_never_overwritten(self, project):
        """Changing the file behind KiCad's back would lose one of the two versions."""
        (project / "~psu.kicad_sch.lck").write_text("{}")
        with pytest.raises(KiCadError, match="Enable KiCad API"):
            designs.editor_of(find_design(project / "psu.kicad_pro"))

    def test_waiting_for_a_dialog(self, project, monkeypatch):
        self._editor(monkeypatch, busy=True)
        (project / "~psu.kicad_sch.lck").write_text("{}")
        with pytest.raises(KiCadError, match="dialog"):
            designs.editor_of(find_design(project / "psu.kicad_pro"))

    def test_tools_read_changes_that_are_not_saved(self, project, monkeypatch):
        self._editor(monkeypatch, OpenDocument("schematic", project / "psu.kicad_sch", True))
        shown = {**read_saved(find_design(project / "psu.kicad_pro")), "sub/buck.kicad_sch": b"(edited)"}
        monkeypatch.setattr(designs, "read_open", lambda _design, _editor: shown)
        path = designs.current_file(project / "sub" / "buck.kicad_sch")
        assert path != project / "sub" / "buck.kicad_sch" and path.read_bytes() == b"(edited)"
        # The project itself is left alone, and the copy is made once.
        assert (project / "sub" / "buck.kicad_sch").read_text() == _sheet("filter.kicad_sch")
        assert designs.current_file(project / "sub" / "buck.kicad_sch") == path

    def test_saved_file_is_read_when_nothing_changed(self, project, monkeypatch):
        self._editor(monkeypatch, OpenDocument("schematic", project / "psu.kicad_sch", False))
        assert designs.current_file(project / "psu.kicad_sch") == project / "psu.kicad_sch"
