"""Tests for comparing a design with an earlier version of it."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from kiassist_utils.kicad import versions
from kiassist_utils.kicad.circuit import Circuit, Part, Pin
from kiassist_utils.kicad.session import Editor, KiCadError, OpenDocument
from kiassist_utils.kicad.versions import Repository, _read_commit, circuit_changes, compare, list_versions

REFERENCE = Path(__file__).parent / "fixtures" / "kicad11"

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def part(reference: str, *nets: str, **more) -> Part:
    more.setdefault("ids", (f"id of {reference}",))
    return Part(reference, pins=[Pin(reference, str(n), net=net) for n, net in enumerate(nets, 1)], **more)


def changes(before, after):
    return circuit_changes(Circuit(before), Circuit(after))


class TestCircuit:
    def test_values_and_fields(self):
        assert changes(
            [
                part("R5", value="10k"), part("R6", value="10k", footprint="A:R_0402"),
                part("U1", fields={"MPN": "X1"}), part("C1"),
            ],
            [
                part("R5", value="22k"), part("R6", value="22k", footprint="A:R_0603"),
                part("U1", fields={"MPN": "X2"}), part("C1", dnp=True),
            ],
        ) == ["C1: not placed any more", "R5, R6: 10k → 22k", "R6: footprint R_0402 → R_0603", "U1: MPN X1 → X2"]

    def test_added_and_removed(self):
        assert changes(
            [part("R1", "A", "B"), part("C9", "A", "GND", value="1uF")],
            [part("R1", "A", "B"), part("C1", "+3V3", "GND", value="100nF", footprint="Capacitor_SMD:C_0402"),
             part("R2", "", "", value="1k"), part("R10", "", "", value="1k")],
        ) == ["C1 added: 100nF, C_0402, on +3V3 and GND", "R2, R10 added: 1k", "C9 removed: 1uF, on A and GND"]

    def test_pins_that_move(self):
        before = [part("U3", "A", "GND", "GND", "GND"), part("U4", "GND", "+3V3"), part("U5", "GND", "+3V3", "")]
        after = [part("U3", "A", "GND", "GND", "+3V3"), part("U4", "GND", "+3V3"), part("U5", "", "+3V3", "GND")]
        assert changes(before, after) == [
            "U3 pin 4 moved from GND to +3V3", "U5 pin 1 disconnected from GND", "U5 pin 3 connected to GND",
        ]

    def test_new_name_of_a_net_is_one_change(self):
        def bus(name):
            return [part(f"U{n}", name, "GND") for n in range(1, 9)]

        assert changes(bus("Net-(U1-SDA)"), bus("/SDA")) == ["The net Net-(U1-SDA) is called /SDA now"]
        # KiCad names a net after one of its pins, which says nothing about the design.
        assert changes(bus("Net-(U1-SDA)"), bus("Net-(U2-SDA)")) == []

    def test_joined_nets(self):
        before = [part("U1", "A", "B"), part("U2", "A", "B")]
        assert changes(before, [part("U1", "A", "A"), part("U2", "A", "A")]) == ["A and B are one net now"]
        assert changes(before, [part("U1", "C", "C"), part("U2", "C", "C")]) == ["A and B are one net now, called C"]
        # A pin that was alone was not a net to speak of.
        alone = [part("U1", "A", "X"), part("U2", "A")]
        assert changes(alone, [part("U1", "A", "A"), part("U2", "A")]) == ["U1 pin 2 moved from X to A"]

    def test_split_net_and_swapped_nets(self):
        before = [part("U1", "A", "B"), part("U2", "A", "B"), part("U3", "A")]
        after = [part("U1", "A", "B"), part("U2", "A", "B"), part("U3", "NEW")]
        assert changes(before, after) == ["U3 pin 1 moved from A to NEW"]
        assert changes(before[:2], [part("U1", "B", "A"), part("U2", "B", "A")]) == [
            "U1 pin 1 and U2 pin 1 moved from A to B", "U1 pin 2 and U2 pin 2 moved from B to A",
        ]

    def test_other_part_numbers(self):
        before = [part("R1", "A", "B", value="1k"), part("R2", "B", "C", value="2k")]
        after = [
            part("R1", "B", "C", value="2k", ids=("id of R2",)), part("R7", "A", "B", value="1k", ids=("id of R1",)),
        ]
        assert changes(before, after) == ["Other part numbers: R2 → R1, R1 → R7"]
        # Deleted and drawn again: another id, but the same part to anyone who reads the schematic.
        assert changes(before, [part("R1", "A", "B", value="1k", ids=("other",)), before[1]]) == []

    def test_part_with_other_pins(self):
        assert changes([part("U1", "A", "B")], [part("U1", "A", "B", "C")]) == ["U1: pin 3 is new"]


# --------------------------------------------------------------- git


def git(folder: Path, *arguments: str) -> None:
    environment = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    subprocess.run(
        # Without its maintenance, which goes on in the background and touches the repository later.
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "maintenance.auto=false",
         "-c", "gc.auto=0", *arguments],
        cwd=folder, env=environment,
        check=True, capture_output=True,
    )


def sheet(text: str, *files: str) -> str:
    return f"(kicad_sch {text} " + " ".join(f'(sheet (property "Sheetfile" "{file}"))' for file in files) + ")"


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """A project in a subfolder, with sheets in subfolders of their own."""
    project = tmp_path / "repository" / "hardware" / "main board"
    (project / "sheets" / "deep").mkdir(parents=True)
    (project / "main.kicad_pro").write_text("{}")
    (project / "main.kicad_sch").write_text(sheet("one", "sheets/power.kicad_sch"))
    (project / "sheets" / "power.kicad_sch").write_text(sheet("one", "deep/ldo.kicad_sch"))
    (project / "sheets" / "deep" / "ldo.kicad_sch").write_text(sheet("one"))
    top = tmp_path / "repository"
    git(top, "init", "-q")
    git(top, "add", "-A")
    git(top, "commit", "-qm", "First version")
    (project / "sheets" / "deep" / "ldo.kicad_sch").write_text(sheet("two"))
    git(top, "commit", "-qam", "Other regulator: 3.3 V → 1.8 V")
    (top / "readme.txt").write_text("text")
    git(top, "add", "-A")
    git(top, "commit", "-qm", "Only a text")
    return project


@needs_git
class TestGit:
    def test_versions_of_the_design(self, repository):
        for name in ("main.kicad_pro", "main.kicad_sch", "sheets/deep/ldo.kicad_sch"):
            found = list_versions(repository / name)
            assert [commit.subject for commit in found] == ["Other regulator: 3.3 V → 1.8 V", "First version"]
        assert len(found[0].id) == 40 and found[0].id.startswith(found[0].short) and found[0].date[:2] == "20"
        assert len(list_versions(repository / "main.kicad_sch", limit=1)) == 1

    def test_reads_sheets_in_subfolders_and_in_a_worktree(self, repository, tmp_path):
        git(repository, "worktree", "add", "-q", str(tmp_path / "other"), "HEAD")
        for project in (repository, tmp_path / "other" / "hardware" / "main board"):
            design = versions.find_design(project / "main.kicad_sch")
            reader = Repository(project)
            for name, text in (("HEAD", "two"), ("HEAD~2", "one")):
                files = _read_commit(reader, reader.commit(name), design)
                assert sorted(files) == ["main.kicad_sch", "sheets/deep/ldo.kicad_sch", "sheets/power.kicad_sch"]
                assert files["sheets/deep/ldo.kicad_sch"].decode() == sheet(text)

    def test_nothing_is_written(self, repository):
        top = repository.parent.parent

        def state():
            return {path: path.stat().st_mtime_ns for path in top.rglob("*")}

        before = state()
        list_versions(repository / "main.kicad_sch")
        reader = Repository(repository)
        _read_commit(reader, reader.commit(), versions.find_design(repository / "main.kicad_sch"))
        assert state() == before

    @pytest.mark.parametrize("name", ["nope", "--output=file", "HEAD:readme.txt", "HEAD; ls", ""])
    def test_names_that_are_no_commit(self, repository, name):
        with pytest.raises(KiCadError, match="no commit"):
            Repository(repository).commit(name)

    def test_design_that_is_not_in_the_commit(self, repository):
        (repository / "fresh.kicad_sch").write_text(sheet("one"))
        with pytest.raises(KiCadError, match="fresh.kicad_sch was not in commit"):
            compare(repository / "fresh.kicad_sch")

    def test_large_files_kept_elsewhere(self, repository):
        (repository / "main.kicad_sch").write_text("version https://git-lfs.github.com/spec/v1\noid sha256:1\nsize 1\n")
        git(repository, "commit", "-qam", "LFS")
        reader = Repository(repository)
        with pytest.raises(KiCadError, match="Git LFS"):
            reader.read(reader.commit(), "main.kicad_sch")

    def test_no_commit_yet(self, tmp_path):
        (tmp_path / "a.kicad_sch").write_text(sheet("one"))
        git(tmp_path, "init", "-q")
        with pytest.raises(KiCadError, match="no commit yet"):
            compare(tmp_path / "a.kicad_sch")

    def test_no_repository(self, tmp_path, monkeypatch):
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
        (tmp_path / "a.kicad_sch").write_text(sheet("one"))
        with pytest.raises(KiCadError, match="is not in a git repository"):
            list_versions(tmp_path / "a.kicad_sch")


def test_git_is_not_installed(tmp_path, monkeypatch):
    (tmp_path / "a.kicad_sch").write_text(sheet("one"))
    monkeypatch.setattr(versions.shutil, "which", lambda _name: None)
    with pytest.raises(KiCadError, match="git is not installed"):
        list_versions(tmp_path / "a.kicad_sch")


@needs_git
def test_git_that_hangs(repository, monkeypatch):
    def hang(command, **options):
        raise subprocess.TimeoutExpired(command, options["timeout"])

    monkeypatch.setattr(versions.subprocess, "run", hang)
    with pytest.raises(KiCadError, match="took too long"):
        list_versions(repository / "main.kicad_sch")


def test_nothing_open_means_nothing_unsaved(tmp_path):
    (tmp_path / "a.kicad_sch").write_text(sheet("one"))
    found = compare(tmp_path / "a.kicad_sch", "saved")
    assert found.same and found.notes == ["There are no changes in KiCad that are not saved."]


def test_file_of_the_other_kind(tmp_path):
    (tmp_path / "a.kicad_sch").write_text(sheet("one"))
    (tmp_path / "b.kicad_pcb").write_text("(kicad_pcb)")
    with pytest.raises(KiCadError, match="b.kicad_pcb is a board, and this design has none"):
        compare(tmp_path / "a.kicad_sch", "b.kicad_pcb")


# --------------------------------------------------------------- with KiCad


@pytest.fixture
def project(tmp_path: Path) -> Path:
    folder = tmp_path / "work" / "kicad11"
    shutil.copytree(REFERENCE, folder)
    return folder


@pytest.mark.kicad
@needs_git
def test_since_the_last_commit(project):
    git(project.parent, "init", "-q")
    git(project.parent, "add", "-A")
    git(project.parent, "commit", "-qm", "First version")
    schematic, board = project / "kicad11.kicad_sch", project / "kicad11.kicad_pcb"
    schematic.write_text(schematic.read_text().replace('"Value" "10k"', '"Value" "22k"', 1))
    text = board.read_text()
    text = text.replace("(translate 120 100)", "(translate 123 104)", 1)  # R3
    board.write_text(text.rstrip()[:-1] + (
        '(gr_rect (start 90 90) (end 140 130) (stroke (width 0.05) (type default)) (fill no) (layer "Edge.Cuts") '
        '(uuid "aaaaaaaa-0000-4000-8000-000000000001")))\n'
    ))
    before = {path: path.read_bytes() for path in project.iterdir()}
    found = compare(project / "kicad11.kicad_pro")
    assert found.schematic == ["R1: 10k → 22k"]
    assert found.board == ["R3 moved by 5 mm", "The board outline changed: not closed → 50 × 40 mm"]
    assert any("malformed outline" in issue for issue in found.solved_issues)
    assert found.before.startswith("commit ") and "(First version)" in found.before and not found.notes
    sheet_, drawn_board = found.pictures
    assert [mark[0] for mark in sheet_.after.marks] == ["changed"] and sheet_.before.view == sheet_.after.view
    assert [mark[0] for mark in drawn_board.before.marks] == ["changed"]
    assert sorted(mark[0] for mark in drawn_board.after.marks) == ["added", "changed"]
    assert {path: path.read_bytes() for path in project.iterdir()} == before


@pytest.mark.kicad
def test_unsaved_changes(project, monkeypatch):
    schematic = project / "kicad11.kicad_sch"
    editor = Editor("ipc://test", documents=(OpenDocument("schematic", schematic, True),))
    now = {schematic.name: schematic.read_bytes().replace(b'"Value" "10k"', b'"Value" "22k"', 1)}
    monkeypatch.setattr(versions, "editor_of", lambda design: None if design.is_board else editor)
    monkeypatch.setattr(versions, "read_open", lambda _design, _editor: now)
    found = compare(schematic, "saved", checks=False, pictures=False)
    assert (found.schematic, found.board) == (["R1: 10k → 22k"], [])
    assert found.after == "the design as it is now, with changes that are not saved"


@pytest.mark.kicad
def test_only_the_drawing_changed(project, tmp_path):
    other = tmp_path / "other.kicad_sch"
    text = (project / "kicad11.kicad_sch").read_text().rstrip()
    other.write_text(text[:-1] + (
        '(text "Hello" (exclude_from_sim no) (at 150 60 0) (effects (font (size 1.27 1.27))) '
        '(uuid "eeeeeeee-0000-4000-8000-000000000001")))\n'
    ))
    found = compare(project / "kicad11.kicad_sch", str(other), checks=False, pictures=False)
    assert found.schematic == ["Only the drawing changed (1 item), no part and no net"] and not found.board
