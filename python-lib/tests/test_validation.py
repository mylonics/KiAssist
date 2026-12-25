"""Tests for :mod:`kiassist_utils.validation` and the validation MCP tools."""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Any, Dict
from unittest import mock

import pytest

from kiassist_utils import validation
from kiassist_utils.mcp_server import in_process_call

FIXTURE_DIR = Path(__file__).parent / "fixtures"
FIXTURE_SCH = FIXTURE_DIR / "test_schematic.kicad_sch"
FIXTURE_PCB = FIXTURE_DIR / "test_pcb.kicad_pcb"


def _call(tool: str, **kwargs: Any) -> Dict[str, Any]:
    return asyncio.run(in_process_call(tool, kwargs))


@pytest.fixture()
def tmp_sch(tmp_path: Path) -> Path:
    dst = tmp_path / "sch.kicad_sch"
    shutil.copy(FIXTURE_SCH, dst)
    return dst


# ---------------------------------------------------------------------------
# ValidationReport
# ---------------------------------------------------------------------------


class TestValidationReport:
    def test_success_starts_true(self):
        r = validation.ValidationReport(tool="t")
        assert r.success is True
        assert r.to_dict()["error_count"] == 0

    def test_error_flips_success(self):
        r = validation.ValidationReport(tool="t")
        r.add("warning", "w", "warn")
        assert r.success is True
        r.add("error", "e", "boom")
        assert r.success is False
        d = r.to_dict()
        assert d["error_count"] == 1
        assert d["warning_count"] == 1
        assert [(kind["severity"], kind["findings"]) for kind in d["kinds"]] == [("error", ["boom"]), ("warning", ["warn"])]

    def test_one_error_does_not_drown_in_a_thousand_warnings(self):
        r = validation.ValidationReport(tool="t")
        for number in range(1000):
            r.add("warning", "lib_symbol_mismatch", f"Symbol '{'C' if number % 2 else 'R'}' differs", f"Symbol X{number % 30} [C] (1, 2)")
        r.add("error", "pin_not_connected", "Pin not connected", "sheet /A/; Symbol U3 Pin 5 [EN, Input, Line] (3, 4)")
        error, warning = r.to_dict()["kinds"]
        assert error["findings"] == ["sheet /A/; Symbol U3 Pin 5 [EN, Input, Line] (3, 4)"] and "not_shown" not in error
        assert error["message"] == "Pin not connected" and "datasheet" in error["hint"]
        assert (warning["count"], len(warning["findings"]), warning["not_shown"]) == (1000, 20, 980)
        assert "message" not in warning and warning["findings"][0] == "Symbol 'R' differs: Symbol X0 [C] (1, 2)"
        assert warning["findings"][1].startswith("Symbol 'C'")  # each text comes before one comes twice
        assert warning["parts"].startswith("X0 (34), ") and warning["parts"].endswith(" and 18 more")
        assert "only" in r.to_dict()["note"]

        [some] = r.to_dict("X17")["kinds"]
        assert some["count"] == len(some["findings"]) == 33
        assert len(r.to_dict("lib_symbol_mismatch")["kinds"][0]["findings"]) == 1000
        nothing = r.to_dict("U9")
        assert nothing["kinds"] == [] and "There is: lib_symbol_mismatch, pin_not_connected" in nothing["note"]

    def test_small_kinds_are_shown_whole(self):
        assert validation._shares([1, 2, 100, 300], 40) == [1, 2, 18, 19]
        assert validation._shares([5] * 50, 20) == [1] * 50

    def test_summary_no_issues(self):
        r = validation.ValidationReport(tool="schematic_lint")
        assert "no issues" in r.to_dict()["summary"]


# ---------------------------------------------------------------------------
# schematic_lint (pure Python)
# ---------------------------------------------------------------------------


class TestSchematicLint:
    def test_clean_fixture_passes(self, tmp_sch: Path):
        report = validation.schematic_lint(tmp_sch)
        # Fixture may have warnings (missing footprint on test components)
        # but must not have parse / duplicate errors.
        assert report.tool == "schematic_lint"
        codes = {i.code for i in report.issues if i.severity == "error"}
        assert codes == set(), f"Unexpected errors: {codes}"

    def test_missing_file(self, tmp_path: Path):
        report = validation.schematic_lint(tmp_path / "nope.kicad_sch")
        assert report.success is False
        assert any(i.code == "file_not_found" for i in report.issues)

    @staticmethod
    def _add(path: Path, *references: str) -> None:
        """Put more parts on the sheet."""
        parts = "".join(
            f'(symbol (lib_id "Device:R") (at {10 * n} 10 0) (property "Reference" "{reference}" (at 0 0 0)))'
            for n, reference in enumerate(references, start=1)
        )
        path.write_text(path.read_text().rstrip().removesuffix(")") + parts + ")")

    def test_duplicate_reference_detected(self, tmp_sch: Path):
        self._add(tmp_sch, "DUP1", "DUP1")
        report = validation.schematic_lint(tmp_sch)
        assert report.success is False
        assert any(i.code == "duplicate_reference" for i in report.issues)

    def test_placeholder_reference_warning(self, tmp_sch: Path):
        self._add(tmp_sch, "R?")
        report = validation.schematic_lint(tmp_sch)
        # Errors are still allowed to be empty; we expect at least the warning.
        assert any(
            i.code == "unannotated_reference" and i.severity == "warning"
            for i in report.issues
        )

    def test_parse_error_reported(self, tmp_path: Path):
        bad = tmp_path / "broken.kicad_sch"
        bad.write_text("(this is not a valid schematic", encoding="utf-8")
        report = validation.schematic_lint(bad)
        assert report.success is False
        assert any(i.code == "parse_error" for i in report.issues)


# ---------------------------------------------------------------------------
# kicad-cli wrappers (mocked)
# ---------------------------------------------------------------------------


class TestKicadCliWrappers:
    def test_run_sch_erc_unavailable(self, tmp_sch: Path, monkeypatch):
        monkeypatch.setattr(validation, "_find_kicad_cli", lambda: None)
        report = validation.run_sch_erc(tmp_sch)
        assert report.available is False
        assert report.success is True  # not a hard error
        assert "kicad-cli" in report.summary

    def test_run_pcb_drc_unavailable(self, tmp_path: Path, monkeypatch):
        # Don't need a real PCB file when the tool is missing.
        pcb = tmp_path / "x.kicad_pcb"
        pcb.write_text("(kicad_pcb)")
        monkeypatch.setattr(validation, "_find_kicad_cli", lambda: None)
        report = validation.run_pcb_drc(pcb)
        assert report.available is False

    def test_run_sch_erc_parses_violations(self, tmp_sch: Path, monkeypatch):
        # Pretend kicad-cli exists and writes a JSON report.
        monkeypatch.setattr(validation, "_find_kicad_cli", lambda: "/fake/kicad-cli")

        def fake_run(args, *, timeout=120.0):
            # args ends with [..., '--output', out_path, str(p)]
            out_path = args[args.index("--output") + 1]
            Path(out_path).write_text(
                """{
                  "violations": [
                    {
                      "type": "lib_symbol_issues",
                      "severity": "error",
                      "description": "Symbol R1 has no footprint",
                      "items": [{"pos": {"x": 10, "y": 20}, "uuid": "abc"}]
                    },
                    {
                      "type": "unconnected",
                      "severity": "warning",
                      "description": "Pin not connected",
                      "items": []
                    }
                  ]
                }""",
                encoding="utf-8",
            )
            return 1, "", ""

        monkeypatch.setattr(validation, "_run_kicad_cli", fake_run)
        report = validation.run_sch_erc(tmp_sch)
        assert report.available is True
        assert report.success is False  # one error
        codes = [i.code for i in report.issues]
        assert "lib_symbol_issues" in codes
        assert "unconnected" in codes


    def test_drc_compares_with_the_schematic_when_there_is_one(self, tmp_path: Path, monkeypatch):
        monkeypatch.setattr(validation, "_find_kicad_cli", lambda: "/fake/kicad-cli")
        commands = []

        def fake_run(args, *, timeout=120.0):
            commands.append(args)
            Path(args[args.index("--output") + 1]).write_text(
                '{"violations": [], "schematic_parity": [{"type": "missing_footprint", "severity": "error", '
                '"description": "Missing footprint R2", "items": []}]}' if "--schematic-parity" in args
                else '{"violations": []}', encoding="utf-8")
            return 0, "", ""

        monkeypatch.setattr(validation, "_run_kicad_cli", fake_run)
        board = tmp_path / "x.kicad_pcb"
        board.write_text("(kicad_pcb)")
        report = validation.run_pcb_drc(board)
        assert report.success and "not compared with a schematic" in report.summary

        (tmp_path / "x.kicad_sch").write_text("(kicad_sch)")
        report = validation.run_pcb_drc(board)
        assert [issue.code for issue in report.issues] == ["missing_footprint"]


# ---------------------------------------------------------------------------
# MCP tool wiring
# ---------------------------------------------------------------------------


class TestValidationMcpTools:
    def test_schematic_lint_tool_returns_ok(self, tmp_sch: Path):
        result = _call("schematic_lint", path=str(tmp_sch))
        assert result["status"] == "ok"
        assert result["data"]["tool"] == "schematic_lint"
        assert "kinds" in result["data"]

    def test_schematic_lint_rejects_bad_extension(self, tmp_path: Path):
        f = tmp_path / "x.txt"
        f.write_text("nope")
        result = _call("schematic_lint", path=str(f))
        assert result["status"] == "error"

    def test_schematic_run_erc_unavailable_returns_ok(
        self, tmp_sch: Path, monkeypatch
    ):
        # When kicad-cli is missing the tool must still return status=ok with
        # available=False so the agent can fall back to schematic_lint.
        monkeypatch.setattr(validation, "_find_kicad_cli", lambda: None)
        result = _call("schematic_run_erc", path=str(tmp_sch))
        assert result["status"] == "ok"
        assert result["data"]["available"] is False

    def test_pcb_run_drc_unavailable_returns_ok(self, monkeypatch):
        monkeypatch.setattr(validation, "_find_kicad_cli", lambda: None)
        result = _call("pcb_run_drc", path=str(FIXTURE_PCB))
        assert result["status"] == "ok"
        assert result["data"]["available"] is False
