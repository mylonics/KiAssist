"""Tests for the KiAssist MCP server (mcp_server.py).

All tools are called via the async ``in_process_call`` helper so the tests
exercise the real tool logic without needing a running MCP process.
"""

from __future__ import annotations

import asyncio
import shutil
import time
from pathlib import Path
from typing import Any, Dict

import pytest

from kiassist_utils.mcp_server import in_process_call

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

FIXTURE_DIR = Path(__file__).parent / "fixtures"
FIXTURE_SCH = FIXTURE_DIR / "test_schematic.kicad_sch"
FIXTURE_SYM = FIXTURE_DIR / "test_symbol_lib.kicad_sym"
FIXTURE_FP = FIXTURE_DIR / "test_footprint.kicad_mod"
FIXTURE_PCB = FIXTURE_DIR / "test_pcb.kicad_pcb"


def _call(tool: str, **kwargs: Any) -> Dict[str, Any]:
    """Synchronous wrapper around in_process_call."""
    return asyncio.run(in_process_call(tool, kwargs))


@pytest.fixture()
def tmp_sch(tmp_path: Path) -> Path:
    dst = tmp_path / "sch.kicad_sch"
    shutil.copy(FIXTURE_SCH, dst)
    return dst


@pytest.fixture()
def tmp_sym(tmp_path: Path) -> Path:
    dst = tmp_path / "sym.kicad_sym"
    shutil.copy(FIXTURE_SYM, dst)
    return dst


@pytest.fixture()
def tmp_fp(tmp_path: Path) -> Path:
    dst = tmp_path / "fp.kicad_mod"
    shutil.copy(FIXTURE_FP, dst)
    return dst


# ===========================================================================
# in_process_call helper
# ===========================================================================


class TestInProcessCall:
    def test_unknown_tool_raises_key_error(self):
        with pytest.raises(KeyError, match="not registered"):
            asyncio.run(in_process_call("this_tool_does_not_exist", {}))


class TestSafeSave:
    """Verify that mutation tools create a .bak backup before writing."""

    def test_backup_created_on_footprint_mutation(self, tmp_fp: Path):
        bak = Path(str(tmp_fp) + ".bak")
        assert not bak.exists()
        _call(
            "footprint_add_pad",
            path=str(tmp_fp),
            number="88",
            pad_type="smd",
            shape="rect",
            x=3.0,
            y=3.0,
            width=1.0,
            height=1.0,
        )
        assert bak.exists(), ".bak file should be created by _safe_save"

    def test_backup_created_on_sym_lib_mutation(self, tmp_sym: Path):
        bak = Path(str(tmp_sym) + ".bak")
        assert not bak.exists()
        lib_result = _call("symbol_lib_open", path=str(tmp_sym))
        name = lib_result["data"]["symbols"][0]
        _call(
            "symbol_lib_modify_symbol",
            path=str(tmp_sym),
            name=name,
            properties={"Description": "backup test"},
        )
        assert bak.exists(), ".bak file should be created by _safe_save"

# ===========================================================================
# Schematic tools
# ===========================================================================


class TestSchematicOpen:
    def test_success(self):
        result = _call("schematic_open", path=str(FIXTURE_SCH))
        assert result["status"] == "ok"
        data = result["data"]
        assert data["component_count"] >= 1
        assert data["paper"] == "A4"

    def test_not_found(self):
        result = _call("schematic_open", path="/nonexistent/file.kicad_sch")
        assert result["status"] == "error"


class TestSchematicListSymbols:
    def test_returns_list(self):
        result = _call("schematic_list_symbols", path=str(FIXTURE_SCH))
        assert result["status"] == "ok"
        assert isinstance(result["data"], list)
        assert len(result["data"]) >= 1

    def test_symbol_fields(self):
        result = _call("schematic_list_symbols", path=str(FIXTURE_SCH))
        sym = result["data"][0]
        assert "reference" in sym
        assert "value" in sym
        assert "position" in sym


class TestSchematicGetSymbol:
    def test_found(self):
        # Get list first to find a valid reference
        symbols = _call("schematic_list_symbols", path=str(FIXTURE_SCH))["data"]
        ref = symbols[0]["reference"]
        result = _call("schematic_get_symbol", path=str(FIXTURE_SCH), reference=ref)
        assert result["status"] == "ok"
        assert result["data"]["reference"] == ref
        assert "properties" in result["data"]
        assert {"number", "name", "type", "net"} == set(result["data"]["pins"][0])

    def test_not_found(self):
        result = _call(
            "schematic_get_symbol", path=str(FIXTURE_SCH), reference="ZZZNOTEXIST"
        )
        assert result["status"] == "error"


class TestSchematicGetNets:
    def test_returns_dict(self):
        result = _call("schematic_get_nets", path=str(FIXTURE_SCH))
        assert result["status"] == "ok"
        assert isinstance(result["data"], dict)


class TestSchematicFindPins:
    def test_find_by_reference(self):
        symbols = _call("schematic_list_symbols", path=str(FIXTURE_SCH))["data"]
        ref = symbols[0]["reference"]
        result = _call(
            "schematic_find_pins", path=str(FIXTURE_SCH), reference=ref
        )
        assert result["status"] == "ok"
        # Each entry has required fields
        for entry in result["data"]:
            assert "symbol_reference" in entry
            assert "pin_number" in entry
            assert "pin_name" in entry


class TestSchematicGetPowerPins:
    def test_returns_list(self):
        symbols = _call("schematic_list_symbols", path=str(FIXTURE_SCH))["data"]
        ref = symbols[0]["reference"]
        result = _call(
            "schematic_get_power_pins", path=str(FIXTURE_SCH), reference=ref
        )
        # May be empty for resistor, but should succeed
        assert result["status"] == "ok"
        assert isinstance(result["data"], list)


class TestSchematicSearch:
    def test_search_finds_match(self):
        # Search for something that exists in the fixture
        result = _call("schematic_search", path=str(FIXTURE_SCH), query="R")
        assert result["status"] == "ok"
        # Should find the resistor
        assert len(result["data"]) >= 1

    def test_search_no_match(self):
        result = _call(
            "schematic_search", path=str(FIXTURE_SCH), query="ZZZNOMATCH_9999"
        )
        assert result["status"] == "ok"
        assert result["data"] == []


# ===========================================================================
# Symbol library tools
# ===========================================================================


class TestSymbolLibOpen:
    def test_success(self):
        result = _call("symbol_lib_open", path=str(FIXTURE_SYM))
        assert result["status"] == "ok"
        assert result["data"]["symbol_count"] >= 1

    def test_not_found(self):
        result = _call("symbol_lib_open", path="/no/such/file.kicad_sym")
        assert result["status"] == "error"


class TestSymbolLibGetSymbol:
    def test_found(self):
        lib_result = _call("symbol_lib_open", path=str(FIXTURE_SYM))
        name = lib_result["data"]["symbols"][0]
        result = _call("symbol_lib_get_symbol", path=str(FIXTURE_SYM), name=name)
        assert result["status"] == "ok"
        assert result["data"]["name"] == name
        assert "pins" in result["data"]

    def test_not_found(self):
        result = _call(
            "symbol_lib_get_symbol", path=str(FIXTURE_SYM), name="NOTEXIST_SYM"
        )
        assert result["status"] == "error"


class TestSymbolLibCreateDeleteSymbol:
    def test_create_and_delete(self, tmp_sym: Path):
        create_result = _call(
            "symbol_lib_create_symbol",
            path=str(tmp_sym),
            name="TEST_NEW_SYM",
            properties={"Description": "A test symbol"},
        )
        assert create_result["status"] == "ok"

        # Verify it appears in the library
        open_result = _call("symbol_lib_open", path=str(tmp_sym))
        assert "TEST_NEW_SYM" in open_result["data"]["symbols"]

        # Delete it
        del_result = _call(
            "symbol_lib_delete_symbol", path=str(tmp_sym), name="TEST_NEW_SYM"
        )
        assert del_result["status"] == "ok"
        assert del_result["data"]["deleted"] is True

    def test_duplicate_create_error(self, tmp_sym: Path):
        lib_result = _call("symbol_lib_open", path=str(tmp_sym))
        existing_name = lib_result["data"]["symbols"][0]
        result = _call(
            "symbol_lib_create_symbol", path=str(tmp_sym), name=existing_name
        )
        assert result["status"] == "error"


class TestSymbolLibModifySymbol:
    def test_modify_existing(self, tmp_sym: Path):
        lib_result = _call("symbol_lib_open", path=str(tmp_sym))
        name = lib_result["data"]["symbols"][0]
        result = _call(
            "symbol_lib_modify_symbol",
            path=str(tmp_sym),
            name=name,
            properties={"Description": "Updated description"},
        )
        assert result["status"] == "ok"

    def test_modify_missing(self, tmp_sym: Path):
        result = _call(
            "symbol_lib_modify_symbol",
            path=str(tmp_sym),
            name="NOTEXIST",
            properties={},
        )
        assert result["status"] == "error"


class TestSymbolLibAddPin:
    def test_add_pin(self, tmp_sym: Path):
        lib_result = _call("symbol_lib_open", path=str(tmp_sym))
        name = lib_result["data"]["symbols"][0]
        result = _call(
            "symbol_lib_add_pin",
            path=str(tmp_sym),
            symbol_name=name,
            pin_number="99",
            pin_name="TEST_PIN",
            electrical_type="input",
            x=5.0,
            y=5.0,
        )
        assert result["status"] == "ok"


class TestSymbolLibBulkUpdate:
    def test_bulk_update(self, tmp_sym: Path):
        result = _call(
            "symbol_lib_bulk_update",
            path=str(tmp_sym),
            properties={"Manufacturer": "ACME"},
        )
        assert result["status"] == "ok"
        assert result["data"]["updated_count"] >= 1


class TestSymbolLibListLibraries:
    def test_returns_list(self):
        result = _call("symbol_lib_list_libraries")
        # May be empty in CI (no KiCad installed), but must not error
        assert result["status"] in ("ok", "error")
        if result["status"] == "ok":
            assert isinstance(result["data"], list)


# ===========================================================================
# Footprint tools
# ===========================================================================


class TestFootprintOpen:
    def test_success(self):
        result = _call("footprint_open", path=str(FIXTURE_FP))
        assert result["status"] == "ok"
        assert "name" in result["data"]
        assert "pad_count" in result["data"]

    def test_not_found(self):
        result = _call("footprint_open", path="/no/such/file.kicad_mod")
        assert result["status"] == "error"


class TestFootprintGetDetails:
    def test_pads_present(self):
        result = _call("footprint_get_details", path=str(FIXTURE_FP))
        assert result["status"] == "ok"
        assert isinstance(result["data"]["pads"], list)


class TestFootprintCreate:
    def test_create_new(self, tmp_path: Path):
        dest = str(tmp_path / "NEW_FP.kicad_mod")
        result = _call(
            "footprint_create",
            path=dest,
            name="NEW_FP",
            description="A test footprint",
            tags="test smd",
            pads=[
                {"number": "1", "type": "smd", "shape": "rect", "x": 0.0, "y": 0.0, "width": 1.5, "height": 1.0},
                {"number": "2", "type": "smd", "shape": "rect", "x": 2.0, "y": 0.0, "width": 1.5, "height": 1.0},
            ],
        )
        assert result["status"] == "ok"
        # Verify the file was created and parses correctly
        verify = _call("footprint_get_details", path=dest)
        assert verify["status"] == "ok"
        assert verify["data"]["pad_count"] == 2


class TestFootprintModify:
    def test_modify_description(self, tmp_fp: Path):
        result = _call(
            "footprint_modify",
            path=str(tmp_fp),
            description="Updated description",
            tags="updated test",
        )
        assert result["status"] == "ok"


class TestFootprintAddRemovePad:
    def test_add_pad(self, tmp_fp: Path):
        before = _call("footprint_get_details", path=str(tmp_fp))["data"]["pad_count"]
        result = _call(
            "footprint_add_pad",
            path=str(tmp_fp),
            number="99",
            pad_type="smd",
            shape="rect",
            x=10.0,
            y=10.0,
            width=1.0,
            height=1.0,
        )
        assert result["status"] == "ok"
        after = _call("footprint_get_details", path=str(tmp_fp))["data"]["pad_count"]
        assert after == before + 1

    def test_remove_pad(self, tmp_fp: Path):
        # Add a pad first
        _call(
            "footprint_add_pad",
            path=str(tmp_fp),
            number="77",
            pad_type="smd",
            shape="rect",
            x=5.0,
            y=5.0,
            width=1.0,
            height=1.0,
        )
        result = _call("footprint_remove_pad", path=str(tmp_fp), number="77")
        assert result["status"] == "ok"
        assert result["data"]["removed"] is True

    def test_remove_missing(self, tmp_fp: Path):
        result = _call("footprint_remove_pad", path=str(tmp_fp), number="NOTEXIST")
        assert result["status"] == "error"


class TestFootprintRenumberPads:
    def test_renumber(self, tmp_fp: Path):
        result = _call("footprint_renumber_pads", path=str(tmp_fp), start=1)
        assert result["status"] == "ok"
        assert result["data"]["renumbered"] >= 1


class TestFootprintListLibraries:
    def test_returns_list(self):
        result = _call("footprint_list_libraries")
        assert result["status"] in ("ok", "error")
        if result["status"] == "ok":
            assert isinstance(result["data"], list)


# ===========================================================================
# IPC Bridge tools
# ===========================================================================


class TestKiCadGetProjectInfo:
    def test_existing_dir(self, tmp_path: Path):
        # Create a fake .kicad_pro file
        pro = tmp_path / "test.kicad_pro"
        pro.write_text("(kicad_project)", encoding="utf-8")
        result = _call("kicad_get_project_info", project_path=str(pro))
        assert result["status"] == "ok"
        assert "schematics" in result["data"]
        assert "is_open" in result["data"]

    def test_not_found(self):
        result = _call("kicad_get_project_info", project_path="/no/such/proj.kicad_pro")
        assert result["status"] == "error"


# ===========================================================================
# Project Context tools
# ===========================================================================


class TestProjectGetContext:
    def test_from_directory(self, tmp_path: Path):
        # Copy a schematic into a temp project dir
        shutil.copy(FIXTURE_SCH, tmp_path / "test.kicad_sch")
        result = _call("project_get_context", project_path=str(tmp_path))
        assert result["status"] == "ok"
        data = result["data"]
        assert data["schematic_count"] >= 1
        assert "bom_entries" in data
        assert "has_memory_file" in data
        # Phase 2 plan requires design rules and library lists
        assert "design_rule_files" in data
        assert "design_rules" in data
        assert "symbol_libraries" in data
        assert "footprint_libraries" in data

    def test_design_rules_parsed(self, tmp_path: Path):
        # Create a minimal .kicad_dru file and verify it appears in context
        dru = tmp_path / "test.kicad_dru"
        dru.write_text("(rules (version 1))", encoding="utf-8")
        result = _call("project_get_context", project_path=str(tmp_path))
        assert result["status"] == "ok"
        assert len(result["data"]["design_rule_files"]) == 1
        assert result["data"]["design_rules"][0]["content"] == "(rules (version 1))"

    def test_unreadable_design_rule_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """Error handling: unreadable .kicad_dru produces empty content string."""
        dru = tmp_path / "unreadable.kicad_dru"
        dru.write_text("(rules)", encoding="utf-8")

        original_read_text = Path.read_text

        def _mock_read_text(self: Path, *args, **kwargs):
            if self == dru:
                raise PermissionError("simulated read failure")
            return original_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", _mock_read_text)

        result = _call("project_get_context", project_path=str(tmp_path))
        assert result["status"] == "ok"
        # The file path is still listed
        assert len(result["data"]["design_rule_files"]) == 1
        # Content falls back to empty string on read error
        assert result["data"]["design_rules"][0]["content"] == ""

    def test_not_found(self):
        result = _call("project_get_context", project_path="/totally/fake/path")
        assert result["status"] == "error"


class TestProjectReadWriteMemory:
    def test_write_then_read(self, tmp_path: Path):
        project_dir = tmp_path
        content = "# KiAssist Project Memory\n\nUse 100nF 0402 caps.\n"

        write_result = _call(
            "project_write_memory",
            project_path=str(project_dir),
            content=content,
        )
        assert write_result["status"] == "ok"
        assert (project_dir / "KIASSIST.md").exists()

        read_result = _call(
            "project_read_memory", project_path=str(project_dir)
        )
        assert read_result["status"] == "ok"
        assert read_result["data"]["content"] == content

    def test_read_missing(self, tmp_path: Path):
        result = _call("project_read_memory", project_path=str(tmp_path))
        assert result["status"] == "error"

    def test_write_missing_dir(self):
        result = _call(
            "project_write_memory",
            project_path="/totally/fake/path",
            content="hello",
        )
        assert result["status"] == "error"

    def test_read_io_error_returns_error_status(self, tmp_path: Path):
        """If KIASSIST.md exists but can't be read, a structured error is returned."""
        import stat
        from unittest.mock import patch
        from kiassist_utils.context.memory import ProjectMemory

        # Write a valid file first, then patch ProjectMemory.read to raise
        mem_path = tmp_path / "KIASSIST.md"
        mem_path.write_text("# memory")

        with patch.object(
            ProjectMemory,
            "read",
            side_effect=OSError("permission denied"),
        ):
            result = _call("project_read_memory", project_path=str(tmp_path))

        assert result["status"] == "error"
        assert "permission denied" in result["message"]


# ===========================================================================
# PCB Editor tools
# ===========================================================================


class TestPCBOpen:
    def test_success(self):
        result = _call("pcb_open", path=str(FIXTURE_PCB))
        assert result["status"] == "ok"
        data = result["data"]
        assert data["nets"] == ["GND", "VCC"]
        assert (data["footprint_count"], data["track_count"], data["via_count"]) == (1, 1, 0)

    def test_not_found(self):
        result = _call("pcb_open", path="/no/such/file.kicad_pcb")
        assert result["status"] == "error"


class TestPCBGetLayerStackup:
    def test_returns_layers(self):
        result = _call("pcb_get_layer_stackup", path=str(FIXTURE_PCB))
        assert result["status"] == "ok"
        assert isinstance(result["data"]["layers"], list)
        assert len(result["data"]["layers"]) >= 2

    def test_not_found(self):
        result = _call("pcb_get_layer_stackup", path="/no/such/file.kicad_pcb")
        assert result["status"] == "error"


class TestPCBNets:
    def test_list_nets(self):
        result = _call("pcb_list_nets", path=str(FIXTURE_PCB))
        assert result["status"] == "ok"
        assert result["data"] == ["GND", "VCC"]

    def test_list_not_found(self):
        result = _call("pcb_list_nets", path="/no/such/file.kicad_pcb")
        assert result["status"] == "error"


class TestPCBFootprints:
    def test_list_footprints(self):
        result = _call("pcb_list_footprints", path=str(FIXTURE_PCB))
        assert result["status"] == "ok"
        fps = result["data"]
        assert isinstance(fps, list)
        assert len(fps) >= 1
        # Check fields
        fp = fps[0]
        assert "reference" in fp
        assert "value" in fp
        assert "layer" in fp
        assert "position" in fp

    def test_get_footprint(self):
        result = _call("pcb_get_footprint", path=str(FIXTURE_PCB), reference="R1")
        assert result["status"] == "ok"
        data = result["data"]
        assert data["reference"] == "R1"
        assert "pads" in data
        assert "pad_count" in data
        assert data["pad_count"] >= 1
        # Pads should have net names from the fixture
        pad_nets = [p["net"] for p in data["pads"]]
        assert "VCC" in pad_nets or "GND" in pad_nets

    def test_get_footprint_not_found(self):
        result = _call("pcb_get_footprint", path=str(FIXTURE_PCB), reference="ZZZZ")
        assert result["status"] == "error"

class TestPCBTracks:
    def test_list_tracks(self):
        result = _call("pcb_list_tracks", path=str(FIXTURE_PCB))
        assert result["status"] == "ok"
        tracks = result["data"]
        assert isinstance(tracks, list)
        assert len(tracks) >= 1
        t = tracks[0]
        assert "start" in t
        assert "end" in t
        assert "layer" in t
        assert "width" in t
        assert t["net"] == "VCC"

    def test_list_not_found(self):
        result = _call("pcb_list_tracks", path="/no/such/file.kicad_pcb")
        assert result["status"] == "error"


class TestPCBVias:
    def test_list_vias_empty(self):
        # The fixture has no vias, but the call should still succeed
        result = _call("pcb_list_vias", path=str(FIXTURE_PCB))
        assert result["status"] == "ok"
        assert isinstance(result["data"], list)

    def test_list_not_found(self):
        result = _call("pcb_list_vias", path="/no/such/file.kicad_pcb")
        assert result["status"] == "error"


# ---------------------------------------------------------------------------
# Wiring contract — guards the Phase 1 agent loop against MCP regressions.
# Bumping the `mcp` package's upper bound in pyproject.toml without these
# tests passing means the chat agent will silently lose its tools.
# ---------------------------------------------------------------------------


class TestMCPWiringContract:
    """End-to-end checks that the MCP integration surface KiAssistAPI
    relies on (mcp.list_tools(), in_process_call) keeps the same shape.
    """

    def test_list_tools_returns_schemas_with_expected_keys(self):
        """``mcp.list_tools()`` must return objects with name / description /
        inputSchema attributes — that is the schema shape KiAssistAPI's
        ``_fetch_mcp_tool_schemas_async`` reads."""
        from kiassist_utils.mcp_server import mcp

        tools = asyncio.run(mcp.list_tools())
        assert tools, "MCP server exposes no tools"
        names = [t.name for t in tools]
        # Sample a handful of tools the agent loop depends on.
        for required in (
            "schematic_open",
            "kicad_draft",
            "kicad_place",
            "web_search",
        ):
            assert required in names, f"missing MCP tool {required!r}"
        # Every tool exposes the trio the agent loop needs to forward to
        # the LLM.  ``inputSchema`` may be None for zero-arg tools but
        # the attribute itself must exist.
        sample = next(t for t in tools if t.name == "schematic_open")
        assert isinstance(sample.name, str) and sample.name
        assert isinstance(sample.description, str)
        assert hasattr(sample, "inputSchema")

    def test_in_process_call_schematic_open_end_to_end(self):
        """Smoke test: full ``in_process_call('schematic_open', …)``
        round-trip returns the canonical ``{status: ok, data: {...}}``
        envelope KiAssistAPI parses."""
        result = _call("schematic_open", path=str(FIXTURE_SCH))
        assert result["status"] == "ok"
        # The envelope's ``data`` field is what the agent loop forwards
        # back to the LLM.  Check it has at least the documented keys.
        data = result["data"]
        assert "component_count" in data
        assert "sheet_count" in data
        assert "version" in data

    def test_in_process_call_web_search_tool_registered(self):
        """The web_search MCP tool moved out of main.py must be callable
        through the same dispatcher used by the streaming chat loop.
        """
        from kiassist_utils.mcp_server import mcp

        tools = asyncio.run(mcp.list_tools())
        web = next((t for t in tools if t.name == "web_search"), None)
        assert web is not None, "web_search MCP tool not registered"
        assert "search" in (web.description or "").lower()


# ---------------------------------------------------------------------------
# Phase 2 — create / save / library_search / schematic_query
# ---------------------------------------------------------------------------


class TestProjectCreate:

    def test_rejects_path_separators_in_name(self, tmp_path: Path):
        result = _call(
            "project_create", directory=str(tmp_path), name="bad/name"
        )
        assert result["status"] == "error"

    def test_rejects_existing_non_empty_dir(self, tmp_path: Path):
        existing = tmp_path / "MyDesign"
        existing.mkdir()
        (existing / "stuff.txt").write_text("x")
        result = _call(
            "project_create", directory=str(tmp_path), name="MyDesign"
        )
        assert result["status"] == "error"
        assert "already exists" in result["message"]

    def test_rejects_missing_parent(self):
        result = _call(
            "project_create", directory="/no/such/dir", name="X"
        )
        assert result["status"] == "error"

class TestLibrarySearch:
    @pytest.fixture
    def project(self, tmp_path, monkeypatch):
        """A project with one symbol and one footprint library of its own."""
        monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path / "no-settings"))
        symbols = "".join(
            f'(symbol "{name}" (property "Reference" "U" (at 0 0 0)) (property "Value" "{name}" (at 0 0 0)) '
            f'(property "Description" "{text}" (at 0 0 0)))'
            for name, text in (("LM358D", "Dual op amp, SOIC"), ("LM358", "Dual op amp"), ("NE555", "Timer"))
        )
        (tmp_path / "chips.kicad_sym").write_text(
            f'(kicad_symbol_lib (version 20241209) (generator "test") {symbols})', encoding="utf-8")
        packages = tmp_path / "packages.pretty"
        packages.mkdir()
        for name in ("SOIC-8_3.9x4.9mm", "SOIC-8-1EP_3.9x4.9mm", "DIP-8"):
            (packages / f"{name}.kicad_mod").write_text(f'(footprint "{name}")', encoding="utf-8")
        for file, tag, name, uri in (
            ("sym-lib-table", "sym_lib_table", "chips", "${KIPRJMOD}/chips.kicad_sym"),
            ("fp-lib-table", "fp_lib_table", "packages", "${KIPRJMOD}/packages.pretty"),
        ):
            (tmp_path / file).write_text(
                f'({tag} (version 7) (lib (name "{name}")(type "KiCad")(uri "{uri}")(options "")(descr "Test {name}")))',
                encoding="utf-8")
        return tmp_path

    def found(self, project, query="", **more):
        result = _call("library_search", query=query, project_path=str(project), **more)
        assert result["status"] == "ok", result
        return [part["lib_id"] for part in result["data"]["found"]]

    def test_finds_parts_and_the_plain_one_first(self, project):
        assert self.found(project, "lm358") == ["chips:LM358", "chips:LM358D"]
        assert self.found(project, "op amp soic") == ["chips:LM358D"]
        assert self.found(project, "chips:NE555") == ["chips:NE555"]
        assert self.found(project, "lm358 timer") == []

    def test_finds_footprints(self, project):
        assert self.found(project, "SOIC-8", kind="footprint")[0] == "packages:SOIC-8_3.9x4.9mm"

    def test_lists_libraries_and_one_library(self, project):
        result = _call("library_search", project_path=str(project))["data"]
        assert result == {"found": [], "libraries": [{"library": "chips", "description": "Test chips"}]}
        assert self.found(project, library="chips", limit=2) == ["chips:LM358", "chips:LM358D"]

    def test_sees_a_library_that_just_changed(self, project):
        assert self.found(project, "BC547") == []
        library = project / "chips.kicad_sym"
        library.write_text(library.read_text().replace("NE555", "BC547"), encoding="utf-8")
        assert self.found(project, "BC547") == ["chips:BC547"]

    def test_says_what_is_wrong(self, project, tmp_path):
        def error(**arguments):
            result = _call("library_search", project_path=str(project), **arguments)
            assert result["status"] == "error"
            return result["message"]

        assert "bogus" in error(query="device", kind="bogus")
        assert "Close: chips." in error(library="chip")
        empty = tmp_path / "empty"
        empty.mkdir()
        assert "Is KiCad installed" in _call("library_search", query="R", project_path=str(empty))["message"]


class TestSchematicQuery:
    def test_summary_question(self, tmp_sch: Path):
        result = _call(
            "schematic_query", path=str(tmp_sch), question="give me a summary"
        )
        assert result["status"] == "ok"
        assert result["data"]["answer_type"] == "summary"
        assert "component_count" in result["data"]["result"]

    def test_bom_question(self, tmp_sch: Path):
        result = _call(
            "schematic_query",
            path=str(tmp_sch),
            question="list all components",
        )
        assert result["status"] == "ok"
        assert result["data"]["answer_type"] == "components"
        assert isinstance(result["data"]["result"], list)

    def test_nets_question(self, tmp_sch: Path):
        result = _call(
            "schematic_query", path=str(tmp_sch), question="what nets exist?"
        )
        assert result["status"] == "ok"
        assert result["data"]["answer_type"] == "nets"
        assert "local_labels" in result["data"]["result"]

    def test_power_question(self, tmp_sch: Path):
        result = _call(
            "schematic_query",
            path=str(tmp_sch),
            question="show me the power nets",
        )
        assert result["status"] == "ok"
        assert result["data"]["answer_type"] == "power"

    def test_fallback_substring_search(self, tmp_sch: Path):
        result = _call(
            "schematic_query", path=str(tmp_sch), question="resistor"
        )
        assert result["status"] == "ok"
        # Must always succeed even on an unrecognised question.
        assert result["data"]["answer_type"] in (
            "search_fallback", "components", "nets", "power", "summary",
        )

    def test_empty_question_rejected(self, tmp_sch: Path):
        result = _call("schematic_query", path=str(tmp_sch), question="   ")
        assert result["status"] == "error"


# ---------------------------------------------------------------------------
# Phase 7 — .bak rotation retention
# ---------------------------------------------------------------------------


class TestBakRotationRetention:
    def _save(self, path: Path) -> None:
        assert _call("symbol_lib_bulk_update", path=str(path), properties={"MPN": "X"})["status"] == "ok"

    def test_creates_canonical_and_rotated_bak(self, tmp_sym: Path):
        self._save(tmp_sym)
        assert Path(f"{tmp_sym}.bak").exists()
        assert len(list(tmp_sym.parent.glob(f"{tmp_sym.name}.bak.*"))) == 1

    def test_rotation_count_capped(self, tmp_sym: Path):
        from kiassist_utils.mcp_server import _BAK_RETENTION_COUNT

        for _ in range(_BAK_RETENTION_COUNT + 5):
            self._save(tmp_sym)
            time.sleep(0.005)  # the names are times in milliseconds
        assert len(list(tmp_sym.parent.glob(f"{tmp_sym.name}.bak.*"))) <= _BAK_RETENTION_COUNT


class TestWithoutKiCad:
    """Editing needs KiCad 11.  The message has to say so."""

    def test_draft(self):
        schematic = FIXTURE_DIR / "kicad11" / "kicad11.kicad_sch"
        result = _call("kicad_draft", path=str(schematic), changes=[{"action": "remove", "references": ["R1"]}])
        assert result["status"] == "error" and "KiCad 11" in result["message"]

    def test_draft_when_a_sheet_is_missing(self, tmp_sch: Path):
        result = _call("kicad_draft", path=str(tmp_sch), changes=[{"action": "remove", "references": ["R1"]}])
        assert result["status"] == "error" and "sub.kicad_sch" in result["message"]

    def test_new_project(self, tmp_path: Path):
        result = _call("project_create", directory=str(tmp_path), name="MyDesign")
        assert result["status"] == "error" and "KiCad 11" in result["message"]
        assert not (tmp_path / "MyDesign").exists()

    def test_status(self):
        result = _call("kicad_status")
        assert result["status"] == "ok"

    def test_unknown_draft(self):
        assert _call("kicad_place", draft_id="d99")["status"] == "error"
        assert _call("kicad_undo", draft_id="d99")["status"] == "error"


class TestLibraryIsCheckedByKiCad:
    """A library that KiCad cannot load would take all its symbols away."""

    @pytest.fixture
    def refusing(self, monkeypatch):
        from kiassist_utils.kicad import libraries

        def refuse(file, original):
            raise libraries.KiCadError(f"KiCad 11 cannot load the result, so {original.name} was left as it was.")

        monkeypatch.setattr("kiassist_utils.mcp_server.check_library", refuse)

    def test_refused_change_leaves_the_file(self, tmp_sym: Path, refusing):
        before = tmp_sym.read_bytes()
        result = _call("symbol_lib_bulk_update", path=str(tmp_sym), properties={"MPN": "X"})
        assert result["status"] == "error" and "left as it was" in result["message"]
        assert tmp_sym.read_bytes() == before


class TestToolsChangeTheFile:
    """Some of these once reported success and changed nothing."""

    def _symbol(self, path: Path, name: str) -> Dict[str, Any]:
        return _call("symbol_lib_get_symbol", path=str(path), name=name)["data"]

    def test_modify_symbol(self, tmp_sym: Path):
        _call("symbol_lib_modify_symbol", path=str(tmp_sym), name="R", properties={"Datasheet": "https://x"})
        properties = self._symbol(tmp_sym, "R")["properties"]
        assert "https://x" in str(properties)

    def test_add_pin(self, tmp_sym: Path):
        count = len(self._symbol(tmp_sym, "R")["pins"])
        _call("symbol_lib_add_pin", path=str(tmp_sym), symbol_name="R", pin_number="9", pin_name="X", electrical_type="passive")
        pins = self._symbol(tmp_sym, "R")["pins"]
        assert len(pins) == count + 1 and pins[-1]["number"] == "9"
