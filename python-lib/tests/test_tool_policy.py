"""Tests for which tools may change what, and where."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from kiassist_utils.mcp_server import mcp
from kiassist_utils.tool_policy import RULES, Access, outside_read, path_problem, review


def test_every_tool_is_classified_and_says_so_to_clients():
    tools = asyncio.run(mcp.list_tools())
    assert {t.name for t in tools} == set(RULES)
    for tool in tools:
        access = RULES[tool.name].access
        assert tool.annotations.readOnlyHint is (access is Access.READ)
        assert tool.annotations.destructiveHint is (access is Access.DELETE)
        # A changing tool must name what it changes, or it could write anywhere.  Else the user is asked each time.
        rule = RULES[tool.name]
        if access is not Access.READ:
            assert rule.summary and (rule.paths or rule.new_place)
            assert set(rule.paths) <= set(tool.inputSchema["properties"])


def test_names_that_sound_like_changes_are_not_reads():
    verbs = ("add", "remove", "delete", "modify", "create", "write", "save", "move", "import", "renumber", "new")
    for name, rule in RULES.items():
        if any(verb in name.split("_") for verb in verbs):
            assert rule.access is not Access.READ, name


@pytest.mark.parametrize(
    "name, arguments, access, always_ask, summary",
    [
        ("schematic_open", {"path": "/p/a.kicad_sch"}, Access.READ, False, "schematic_open"),
        ("symbol_lib_create_symbol", {"path": "/p/a.kicad_sym", "name": "LM358"},
         Access.WRITE, False, "Create the symbol LM358"),
        ("symbol_lib_create_symbol", {"path": "/p/a.kicad_sym", "name": "LM358", "replace": True},
         Access.DELETE, True, "Create the symbol LM358 in place of the one that is there"),
        ("symbol_lib_modify_symbol", {
            "path": "/p/a.kicad_sym", "name": "LM358", "pins": [{"number": "1", "type": "input"}, {"number": "4-6"}],
            "add_pins": [{"number": "9"}], "properties": {"MPN": "x"},
        }, Access.WRITE, False, "Change the symbol LM358: pins 1, 4-6 changed, 9 added, MPN"),
        ("symbol_lib_modify_symbol", {"path": "/p/a.kicad_sym", "name": "*", "properties": {"MPN": "x"}},
         Access.WRITE, False, "Change every symbol: MPN"),
        ("footprint_modify", {"path": "/p/a.kicad_mod", "pads": [{"numbers": "1-10", "outside": 0.4}], "remove_pads": ["3"]},
         Access.DELETE, True, "Change the footprint: pads 3 removed, 1-10 changed"),
        ("symbol_lib_delete_symbol", {"path": "/p/a.kicad_sym", "name": "LM358"},
         Access.DELETE, True, "Delete the symbol LM358"),
        ("part_import", {"lcsc": "C8734", "target_sym_lib": "/p/a.kicad_sym", "overwrite": True},
         Access.DELETE, True, "Import C8734 into your libraries"),
        ("part_import", {"lcsc": "C8734"}, Access.READ, False, "Import C8734 into your libraries"),
        ("part_import", {"lcsc": "C8734", "project_path": "/p"}, Access.WRITE, False, "Import C8734 into your libraries"),
        ("part_import", {"lcsc": "C8734", "target_sym_lib": "/p/a.kicad_sym"},
         Access.WRITE, False, "Import C8734 into your libraries"),
        ("project_create", {"directory": "/d", "name": "psu"},
         Access.WRITE, True, "Create the project psu in /d"),
        ("board_fit_print", {"path": "/p/a.kicad_pcb"}, Access.WRITE, False, "Make a PDF of the board in its real size"),
        ("made_up_tool", {"path": "/p/x"}, Access.DELETE, True, "Run made_up_tool"),
    ],
)
def test_review(name, arguments, access, always_ask, summary):
    call = review(name, arguments)
    assert (call.access, call.always_ask, call.summary) == (access, always_ask, summary)


def test_programs_are_only_installed_after_a_yes():
    call = review("router_install", {})
    assert call.access is Access.WRITE and call.always_ask and path_problem(call, []) is None
    for word in ("KiCadRoutingTools", "MIT", "80 MB", "GitHub"):  # what the user needs to decide
        assert word in call.summary


def test_what_is_read_outside_the_project(tmp_path):
    project, firmware = tmp_path / "hardware", tmp_path / "firmware"
    (project / "src").mkdir(parents=True)
    firmware.mkdir()
    (firmware / "main.c").write_text("")
    design = str(project / "a.kicad_pro")
    read = lambda value: outside_read("design_firmware_pins", {"path": design, "firmware": str(value)}, project)  # noqa: E731
    assert read("") is None and read("src") is None and read("../firmware") == firmware.resolve()
    # Without a folder it is the one of the design, which may be another project.
    assert outside_read("design_firmware_pins", {"path": str(firmware / "b.kicad_sch")}, project) == firmware.resolve()
    assert read(project / "src") is None and read(tmp_path / "missing") is None
    assert read(firmware) == firmware.resolve() and read(firmware / "main.c") == (firmware / "main.c").resolve()
    (project / "link").symlink_to(firmware)
    assert read(project / "link") == firmware.resolve()
    assert outside_read("part_check_pins", {"datasheet": str(firmware / "main.c")}, project)
    assert outside_read("part_check_pins", {"reference": "U1"}, project) is None
    assert outside_read("schematic_open", {"path": str(firmware / "main.c")}, project) is None


class TestPaths:
    def _problem(self, path: str, *roots: Path):
        return path_problem(review("symbol_lib_create_symbol", {"path": path}), roots)

    def test_inside_the_project_is_fine(self, tmp_path):
        assert self._problem(str(tmp_path / "sub" / "a.kicad_sch"), tmp_path) is None

    def test_single_file_can_be_allowed(self, tmp_path):
        lib = tmp_path / "mine.kicad_sym"
        assert self._problem(str(lib), lib) is None
        assert self._problem(str(tmp_path / "other.kicad_sym"), lib)

    @pytest.mark.parametrize("path", ["/etc/a.kicad_sch", "{root}/../a.kicad_sch", "{root}-2/a.kicad_sch", "a.kicad_sch"])
    def test_outside_is_refused(self, tmp_path, path):
        assert self._problem(path.format(root=tmp_path), tmp_path)

    def test_link_out_of_the_project_is_refused(self, tmp_path):
        project, elsewhere = tmp_path / "project", tmp_path / "elsewhere"
        project.mkdir()
        elsewhere.mkdir()
        (project / "link").symlink_to(elsewhere)
        assert "outside" in self._problem(str(project / "link" / "a.kicad_sch"), project)

    def test_nothing_can_be_changed_without_a_project(self):
        assert "No project is open" in self._problem("/p/a.kicad_sch")

    def test_reads_and_new_projects_are_not_limited(self, tmp_path):
        assert path_problem(review("schematic_open", {"path": "/elsewhere/a.kicad_sch"}), [tmp_path]) is None
        assert path_problem(review("project_create", {"directory": "/d", "name": "n"}), []) is None
