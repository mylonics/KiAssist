"""Tests for the search index: libraries are only read when they changed."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kiassist_utils.importer.library_index import LibraryIndex
from kiassist_utils.kicad_parser.symbol_lib import SymbolLibrary

SYMBOL = """  (symbol "{name}"
    (property "Reference" "U" (at 0 0 0))
    (property "Value" "{name}" (at 0 0 0))
    (property "Description" "{text}" (at 0 0 0))
    (property "ki_keywords" "regulator" (at 0 0 0))
  )
"""


def write_library(path: Path, **symbols: str) -> None:
    body = "".join(SYMBOL.format(name=name, text=text) for name, text in symbols.items())
    path.write_text(f'(kicad_symbol_lib (version 20241209) (generator "test")\n{body})\n', encoding="utf-8")


def make_project(folder: Path, libraries: dict[str, Path]) -> Path:
    folder.mkdir()
    rows = "".join(
        f'  (lib (name "{name}")(type "KiCad")(uri "{path.as_posix()}")(options "")(descr ""))\n'
        for name, path in libraries.items()
    )
    (folder / "sym-lib-table").write_text(f"(sym_lib_table\n  (version 7)\n{rows})\n", encoding="utf-8")
    return folder


@pytest.fixture
def libraries(tmp_path, monkeypatch):
    """Two libraries, and the list of files that were read."""
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path / "no-settings"))
    write_library(tmp_path / "power.kicad_sym", LM317="Adjustable regulator")
    write_library(tmp_path / "logic.kicad_sym", SN74="Gate")
    read = []
    load = SymbolLibrary.load
    monkeypatch.setattr(SymbolLibrary, "load", lambda path: read.append(Path(path).name) or load(path))
    return tmp_path, read


def names(index: LibraryIndex, query: str) -> list[str]:
    return [found["name"] for found in index.search_symbols(query)]


def test_unchanged_libraries_are_not_read_again(libraries):
    folder, read = libraries
    project = make_project(folder / "one", {"power": folder / "power.kicad_sym", "logic": folder / "logic.kicad_sym"})
    LibraryIndex(project).build()
    assert sorted(read) == ["logic.kicad_sym", "power.kicad_sym"]
    read.clear()

    index = LibraryIndex(project)
    assert names(index, "regulator") == ["LM317", "SN74"]  # by keyword, before anything is read
    write_library(folder / "logic.kicad_sym", SN74="Gate", SN75="Driver")
    index.build()
    assert read == ["logic.kicad_sym"]
    assert names(index, "sn7") == ["SN74", "SN75"]


def test_other_projects_share_what_was_read(libraries):
    folder, read = libraries
    shared = {"power": folder / "power.kicad_sym"}
    LibraryIndex(make_project(folder / "one", shared)).build()
    read.clear()

    index = LibraryIndex(make_project(folder / "two", {**shared, "logic": folder / "logic.kicad_sym"}))
    assert not index.is_ready
    index.build()
    assert read == ["logic.kicad_sym"]
    index.set_project_dir(folder / "one")
    index.build()
    assert read == ["logic.kicad_sym"]
    assert names(index, "sn74") == []


def test_a_library_folder_is_read_again_when_a_file_changes(libraries):
    folder, read = libraries
    packed = folder / "packed.kicad_symdir"
    packed.mkdir()
    write_library(packed / "a.kicad_sym", A1="First")
    project = make_project(folder / "one", {"packed": packed})
    index = LibraryIndex(project)
    index.build()
    index.build()
    assert read == ["packed.kicad_symdir"]
    os.utime(packed / "a.kicad_sym", (1, 1))
    index.build()
    assert read == ["packed.kicad_symdir"] * 2
