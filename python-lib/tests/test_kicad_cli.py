"""Tests for finding and running kicad-cli, and for reading its reports."""

from __future__ import annotations

import json
import plistlib
import sys
import threading
import time
from pathlib import Path

import pytest

from kiassist_utils import validation
from kiassist_utils.cancellation import Cancelled, cancel_scope
from kiassist_utils.kicad import cli


def _mac_install(root: Path, folder: str, version: str) -> Path:
    exe = root / folder / "KiCad.app" / "Contents" / "MacOS" / "kicad-cli"
    exe.parent.mkdir(parents=True)
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    (exe.parent.parent / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleShortVersionString": version})
    )
    return exe


@pytest.mark.parametrize(
    "text, expected",
    [("11.0.0-rc1", (11, 0, 0)), ("10.0.9", (10, 0, 9)), ("", ()), ("nightly", ())],
)
def test_parse_version(text, expected):
    assert cli.parse_version(text) == expected


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS bundle layout")
class TestDiscovery:
    @pytest.fixture(autouse=True)
    def _isolated(self, monkeypatch):
        monkeypatch.delenv("KICAD_CLI", raising=False)
        monkeypatch.setattr(cli.shutil, "which", lambda _name: None)

    def test_finds_install_that_is_not_on_path(self, tmp_path, monkeypatch):
        exe = _mac_install(tmp_path, "KiCad", "11.0.0-rc1")
        monkeypatch.setattr(cli, "_install_locations", lambda: [exe])
        found = cli.find_kicad_cli()
        assert found is not None and found.path == exe
        assert found.version == (11, 0, 0)
        assert found.supports_api

    def test_prefers_newest_and_honours_minimum(self, tmp_path, monkeypatch):
        old = _mac_install(tmp_path, "KiCad 10", "10.0.9")
        monkeypatch.setattr(cli, "_install_locations", lambda: [old])
        assert cli.find_kicad_cli().path == old
        assert cli.find_kicad_cli(cli.MIN_API_VERSION) is None
        new = _mac_install(tmp_path, "KiCad 11", "11.0.0")
        monkeypatch.setattr(cli, "_install_locations", lambda: [old, new])
        assert cli.find_kicad_cli().path == new

    def test_env_override_wins(self, tmp_path, monkeypatch):
        old = _mac_install(tmp_path, "KiCad 10", "10.0.9")
        new = _mac_install(tmp_path, "KiCad 11", "11.0.0")
        monkeypatch.setattr(cli, "_install_locations", lambda: [new])
        monkeypatch.setenv("KICAD_CLI", str(old))
        assert cli.find_kicad_cli().path == old


@pytest.mark.skipif(sys.platform == "win32", reason="uses a shell script")
class TestRun:
    def _script(self, tmp_path: Path, body: str) -> Path:
        exe = tmp_path / "fake-cli"
        exe.write_text(f"#!/bin/sh\n{body}\n")
        exe.chmod(0o755)
        return exe

    def test_returns_output_and_code(self, tmp_path):
        exe = self._script(tmp_path, 'echo "$1"; echo oops >&2; exit 3')
        assert cli.run_kicad_cli(exe, ["hi"]) == (3, "hi\n", "oops\n")

    def test_timeout_is_reported(self, tmp_path):
        exe = self._script(tmp_path, "exec sleep 30")
        code, _out, err = cli.run_kicad_cli(exe, [], timeout=0.3)
        assert code == 124 and "timed out" in err

    def test_stop_ends_the_process_promptly(self, tmp_path):
        exe = self._script(tmp_path, "exec sleep 30")
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        started = time.monotonic()
        with cancel_scope(stop), pytest.raises(Cancelled):
            cli.run_kicad_cli(exe, [])
        assert time.monotonic() - started < 5


class TestReports:
    def test_erc_violations_are_read_from_every_sheet(self):
        text = json.dumps({
            "sheets": [
                {"path": "/", "violations": [
                    {"type": "pin_not_connected", "severity": "error", "description": "Pin not connected",
                     "items": [{"description": "Symbol R1 Pin 1", "pos": {"x": 1, "y": 2}, "uuid": "u1"},
                               {"description": "Label 'A'", "pos": {"x": 3, "y": 4}, "uuid": "u2"}]},
                ]},
                {"path": "/PSU/", "violations": [
                    {"type": "power_pin_not_driven", "severity": "warning", "description": "Not driven", "items": []},
                ]},
            ],
        })
        issues = validation._parse_kicad_report_json(text)
        assert [i["code"] for i in issues] == ["pin_not_connected", "power_pin_not_driven"]
        # What has no name can only be found by its id.
        assert issues[0]["location"] == "Symbol R1 Pin 1 (1, 2); Label 'A' (3, 4) [u2]"
        assert issues[1]["location"] == "sheet /PSU/"

    def test_drc_reports_unrouted_and_parity_as_well_as_violations(self):
        item = {"severity": "error", "description": "d", "items": []}
        text = json.dumps({
            "violations": [{**item, "type": "clearance"}],
            "unconnected_items": [{**item, "type": "unconnected_items"}],
            "schematic_parity": [{**item, "type": "missing_footprint"}],
        })
        codes = [i["code"] for i in validation._parse_kicad_report_json(text)]
        assert codes == ["clearance", "unconnected_items", "missing_footprint"]

    def test_missing_report_is_an_error_even_when_the_exit_code_is_zero(self, tmp_path, monkeypatch):
        sch = tmp_path / "a.kicad_sch"
        sch.write_text("(kicad_sch)")
        monkeypatch.setattr(validation, "_find_kicad_cli", lambda: "/fake/kicad-cli")
        monkeypatch.setattr(validation, "_run_kicad_cli", lambda args, **_: (0, "", ""))
        report = validation.run_sch_erc(sch)
        assert report.success is False
        assert report.issues[0].code == "kicad_cli_failed"
