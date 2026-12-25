"""The plugin for Claude Code and other agents: manifest, packages and tools."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import tomllib
from importlib import metadata
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[2]
SERVER = (ROOT / "plugin" / "server.py").read_text(encoding="utf-8")


def _script_requirements() -> dict[str, Requirement]:
    header = re.search(r"^# /// script\n(.*?)^# ///$", SERVER, re.M | re.S).group(1)
    data = tomllib.loads(re.sub(r"^# ?", "", header, flags=re.M))
    assert data["requires-python"] == _project()["requires-python"]
    return {canonicalize_name(r.name): r for r in map(Requirement, data["dependencies"])}


def _project() -> dict:
    return tomllib.loads((ROOT / "python-lib" / "pyproject.toml").read_text(encoding="utf-8"))["project"]


def test_the_plugin_uses_the_same_packages_as_the_app():
    script = _script_requirements()
    app = {canonicalize_name(r.name): r for r in map(Requirement, _project()["dependencies"])}
    kicad = Requirement(re.search(r'^KICAD_PYTHON = "(.+)"$', SERVER, re.M).group(1))
    assert str(kicad) == str(app["kicad-python-nightly"])

    # uv cannot install that package, so what it needs is listed by hand.
    needed = {
        canonicalize_name(r.name): r
        for r in map(Requirement, metadata.requires("kicad-python-nightly"))
        if r.marker is None or r.marker.evaluate({"python_version": "3.12", "extra": ""})
    }
    assert needed.keys() <= script.keys()
    for name, requirement in script.items():
        if name != "pip":
            assert requirement.specifier == (needed.get(name) or app[name]).specifier, name


def test_manifest_points_to_existing_files():
    manifest = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
    assert [entry["name"] for entry in market["plugins"]] == [manifest["name"]]
    for folder in manifest["skills"]:
        assert list((ROOT / folder).glob("*/SKILL.md"))
    script = manifest["mcpServers"]["kiassist"]["args"][-1]
    assert Path(script.replace("${CLAUDE_PLUGIN_ROOT}", str(ROOT))).is_file()


@pytest.fixture
def ask(tmp_path):
    """Call tools of the server as another agent does; returns the answers."""
    async def talk(calls):
        server = StdioServerParameters(
            command=sys.executable, args=["-m", "kiassist_utils.mcp_server"], cwd=str(tmp_path),
            env={**os.environ, "PYTHONPATH": str(ROOT / "python-lib")},
        )
        async with stdio_client(server) as streams, ClientSession(*streams) as session:
            await session.initialize()
            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            answers = []
            for name, arguments in calls:
                arguments = arguments(answers) if callable(arguments) else arguments
                answers.append(json.loads((await session.call_tool(name, arguments)).content[0].text))
            return tools, answers

    return lambda *calls: asyncio.run(talk(calls))


def test_other_agents_have_to_name_the_changes(ask):
    tools, [answer] = ask(("kicad_place", {"draft_id": "d1", "changes": ["Anything"]}))
    assert "web_search" not in tools and "kicad_draft" in tools
    place = tools["kicad_place"]
    assert set(place.inputSchema["required"]) == {"draft_id", "changes"}
    assert place.annotations.readOnlyHint is False
    # Claude Code asks before these in every mode, also when it otherwise does not.
    always = {name for name, tool in tools.items() if (tool.meta or {}).get("anthropic/requiresUserInteraction") is True}
    assert always == {"kicad_place", "symbol_lib_delete_symbol", "footprint_remove_pad", "project_create", "router_install"}
    assert answer["status"] == "error" and "no draft" in answer["message"]


@pytest.mark.kicad
def test_other_agents_cannot_place_something_else_than_they_say(ask, tmp_path):
    shutil.copytree(Path(__file__).parent / "fixtures" / "kicad11", tmp_path / "kicad11")
    schematic = next((tmp_path / "kicad11").glob("*.kicad_sch"))
    draft = {"path": str(schematic), "changes": [
        {"action": "add_symbol", "lib_id": "Device:C", "x": 50.8, "y": 50.8, "value": "100nF"},
    ]}
    _tools, [made, refused, placed, undone] = ask(
        ("kicad_draft", draft),
        ("kicad_place", lambda done: {"draft_id": done[0]["data"]["draft_id"], "changes": ["Tidy up"]}),
        ("kicad_place", lambda done: {"draft_id": done[0]["data"]["draft_id"], "changes": done[0]["data"]["changes"]}),
        ("kicad_undo", lambda done: {"draft_id": done[0]["data"]["draft_id"]}),
    )
    assert made["status"] == "ok", made
    assert refused["status"] == "error" and made["data"]["changes"][0] in refused["message"]
    assert placed["data"]["placed"] and undone["data"]["undone"]
