"""Tests for detecting changes to a project's files."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kiassist_utils.context.project_files import project_dir, project_signature


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "demo.kicad_pro").write_text("{}")
    (tmp_path / "demo.kicad_sch").write_text("(kicad_sch)")
    return tmp_path


def test_stable_while_nothing_changes(project):
    assert project_signature(project) == project_signature(project / "demo.kicad_pro")


def test_changes_with_content_time_new_sheet_and_notes(project):
    seen = {project_signature(project)}
    sch = project / "demo.kicad_sch"
    sch.write_text("(kicad_sch (version 1))")
    seen.add(project_signature(project))
    os.utime(sch, (1, 1))
    seen.add(project_signature(project))
    (project / "sheets").mkdir()
    (project / "sheets" / "psu.kicad_sch").write_text("(kicad_sch)")
    seen.add(project_signature(project))
    (project / "KIASSIST.md").write_text("note")
    seen.add(project_signature(project))
    assert len(seen) == 5


def test_backups_and_hidden_folders_do_not_count(project):
    before = project_signature(project)
    for folder in ("demo-backups", ".history"):
        (project / folder).mkdir()
        (project / folder / "old.kicad_sch").write_text("(kicad_sch)")
    assert project_signature(project) == before


def test_project_dir(project):
    assert project_dir(project) == project
    assert project_dir(project / "demo.kicad_pro") == project
