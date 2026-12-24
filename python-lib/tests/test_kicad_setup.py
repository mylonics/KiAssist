"""Turning on KiCad's API and adding the dock, on made-up settings files."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiassist_utils.kicad import setup
from kiassist_utils.kicad.cli import KiCadCli
from kiassist_utils.kicad.session import KiCadError

ADDRESS = "http://127.0.0.1:42001/abc"


@pytest.fixture
def settings(tmp_path, monkeypatch):
    folder = tmp_path / "11.0"
    folder.mkdir()
    (tmp_path / "10.0").mkdir()
    (folder / "kicad_common.json").write_text(json.dumps({"api": {"enable_server": False, "interpreter_path": "py"}, "x": 1}))
    (folder / "eeschema.json").write_text(json.dumps({
        "aui": {"remote_symbol_show": False, "other": 5},
        "remote_symbols": {"last_used_provider_id": "p1", "providers": [
            {"provider_id": "p1", "metadata_url": "https://parts.example", "display_name_override": "Parts"},
            {"provider_id": "old", "metadata_url": "http://127.0.0.1:1/old", "display_name_override": "KiAssist"},
        ]},
    }))
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(setup, "find_kicad_cli", lambda minimum=(): KiCadCli(Path("kicad-cli"), (11, 0, 0)))
    monkeypatch.setattr(setup, "kicad_is_running", lambda: False)
    return folder


def _read(folder: Path, name: str):
    return json.loads((folder / name).read_text())


def test_apply_changes_only_what_is_needed(settings):
    before = setup.status(ADDRESS)
    assert (before["api_on"], before["dock_added"], before["opened_once"]) == (False, False, True)
    setup.apply(ADDRESS)
    setup.apply(ADDRESS)  # twice makes no difference
    after = setup.status(ADDRESS)
    assert after["api_on"] and after["dock_added"]
    common, schematic = _read(settings, "kicad_common.json"), _read(settings, "eeschema.json")
    assert common == {"api": {"enable_server": True, "interpreter_path": "py"}, "x": 1}
    assert schematic["aui"] == {"remote_symbol_show": True, "other": 5}
    names = [(p["display_name_override"], p["metadata_url"]) for p in schematic["remote_symbols"]["providers"]]
    assert names == [("Parts", "https://parts.example"), ("KiAssist", ADDRESS)]
    assert schematic["remote_symbols"]["last_used_provider_id"] == schematic["remote_symbols"]["providers"][1]["provider_id"]
    assert sorted(p.name for p in settings.iterdir()) == ["eeschema.json", "kicad_common.json"]


@pytest.mark.parametrize("prefix, others, after", [
    ("remote", False, "kiassist"), ("mine", False, "mine"), ("remote", True, "remote"),
])
def test_name_of_the_libraries(settings, prefix, others, after):
    schematic = _read(settings, "eeschema.json")
    schematic["remote_symbols"]["library_prefix"] = prefix
    if not others:
        schematic["remote_symbols"]["providers"].pop(0)
    (settings / "eeschema.json").write_text(json.dumps(schematic))
    setup.apply(ADDRESS)
    setup.apply(ADDRESS)
    assert _read(settings, "eeschema.json")["remote_symbols"]["library_prefix"] == after


def test_nothing_changes_while_kicad_runs(settings, monkeypatch):
    monkeypatch.setattr(setup, "kicad_is_running", lambda: True)
    before = (settings / "eeschema.json").read_bytes()
    with pytest.raises(KiCadError, match="Close KiCad"):
        setup.apply(ADDRESS)
    assert (settings / "eeschema.json").read_bytes() == before


def test_kicad_that_was_never_opened(settings):
    (settings / "eeschema.json").unlink()
    assert setup.status(ADDRESS)["opened_once"] is False
    with pytest.raises(KiCadError, match="once"):
        setup.apply(ADDRESS)


def test_without_kicad(settings, monkeypatch):
    monkeypatch.setattr(setup, "find_kicad_cli", lambda minimum=(): None)
    status = setup.status(ADDRESS)
    assert status["kicad_version"] == "" and not status["can_edit"] and not status["api_on"]


def test_same_id_as_kicad_gives():
    # KiCad: "provider-" and the start of the SHA-256 of the address in lower case.
    assert setup._provider_id("HTTP://127.0.0.1:42001/abc/") == setup._provider_id(ADDRESS)


def test_running_programs(monkeypatch):
    monkeypatch.setattr(setup, "running_editors", lambda timeout_ms=0: [])
    listing = "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad\n/bin/zsh\n"
    monkeypatch.setattr(setup.sys, "platform", "darwin")
    monkeypatch.setattr(setup.subprocess, "run", lambda *a, **k: type("R", (), {"stdout": listing})())
    assert setup.kicad_is_running()
    listing = "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli\n/bin/zsh\n"
    assert not setup.kicad_is_running()


def test_kicad_cli_leaves_no_settings_behind(tmp_path, monkeypatch):
    """KiCad asks to import older settings only while it has none itself."""
    from kiassist_utils.kicad.cli import settings_environment

    monkeypatch.setenv("KICAD_CONFIG_HOME", str(tmp_path))
    own = settings_environment((11, 0, 0))["KICAD_CONFIG_HOME"]
    assert Path(own).is_dir() and Path(own) != tmp_path
    (tmp_path / "11.0").mkdir()
    (tmp_path / "11.0" / "kicad_common.json").write_text("{}")
    assert settings_environment((11, 0, 0)) == {}
    assert settings_environment((12, 0, 0)) != {}
